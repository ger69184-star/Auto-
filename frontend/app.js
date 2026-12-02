"use strict";

const STATUS_LABEL = {
  new: "Новое",
  authentic: "Подлинное",
  fake: "Подделка",
  bought: "Куплено",
  skipped: "Пропущено",
};

let filtersCache = [];

// ---------- helpers ----------
async function api(method, path, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  if (!res.ok) {
    let msg = "Ошибка запроса";
    try { msg = (await res.json()).detail || msg; } catch (_) {}
    throw new Error(msg);
  }
  if (res.status === 204) return null;
  return res.json();
}

function toast(msg, isError) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.style.borderColor = isError ? "var(--red)" : "var(--line)";
  t.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), 2600);
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function scoreColor(s) {
  if (s >= 80) return "var(--green)";
  if (s >= 50) return "var(--yellow)";
  if (s >= 25) return "var(--accent)";
  return "var(--muted)";
}

function fmtPrice(p) {
  if (p == null) return "—";
  return new Intl.NumberFormat("ru-RU").format(p) + " ₽";
}

// ---------- nav ----------
document.querySelectorAll(".nav-btn").forEach((b) => {
  b.addEventListener("click", () => switchTab(b.dataset.tab));
});

function switchTab(tab) {
  document.querySelectorAll(".nav-btn").forEach((b) =>
    b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll(".tab").forEach((s) =>
    s.classList.toggle("active", s.id === "tab-" + tab));
  if (tab === "feed") { loadFeed(); loadScanStatus(); }
  if (tab === "review") loadReview();
  if (tab === "filters") loadFilters();
  if (tab === "photo") loadPhoto();
  if (tab === "settings") loadSettings();
  if (tab === "stats") loadStats();
}

// ---------- listing card ----------
function cardHtml(l) {
  const img = l.image_url
    ? `<img src="${esc(l.image_url)}" alt="" onerror="this.style.display='none'" />`
    : "нет фото";
  const brand = l.brand ? `<span class="brand-badge">${esc(l.brand)}</span>` : "";
  const reasons = (l.reasons || []).map((r) => `<li>${esc(r)}</li>`).join("");
  const status = l.status || "new";
  const ct = l.created_at ? Date.parse(l.created_at.replace(" ", "T") + "Z") : 0;
  const isNew = ct && (Date.now() - ct) < 15 * 60000;
  const newBadge = isNew ? `<span class="new-badge">🆕</span>` : "";
  return `
  <div class="card" data-id="${l.id}">
    <div class="thumb">
      ${img}
      <span class="score-badge" style="color:${scoreColor(l.score)}">${l.score}</span>
    </div>
    <div class="body">
      <div class="title">${newBadge}${esc(l.title || "(без названия)")}</div>
      <div class="meta">
        <span class="price">${fmtPrice(l.price)}</span>
        ${brand}
        <span class="loc">${esc(l.location || "")}</span>
      </div>
      <div class="meta"><span class="status-pill status-${status}">${STATUS_LABEL[status] || status}</span></div>
      ${reasons ? `<ul class="reasons">${reasons}</ul>` : ""}
      ${l.url ? `<a class="muted" href="${esc(l.url)}" target="_blank" rel="noopener">Открыть на Avito ↗</a>` : ""}
      <input class="note-input" placeholder="Заметка (подлинность, швы, договорённость…)"
             value="${esc(l.note)}" data-note="${l.id}" />
      <div class="actions">
        <button class="btn sm green" data-act="authentic">Подлинное</button>
        <button class="btn sm red" data-act="fake">Подделка</button>
        <button class="btn sm purple" data-act="bought">Куплено</button>
        <button class="btn sm" data-act="skipped">Пропустить</button>
      </div>
    </div>
  </div>`;
}

function bindCardActions(root) {
  root.querySelectorAll(".card").forEach((card) => {
    const id = card.dataset.id;
    card.querySelectorAll("[data-act]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api("PATCH", `/api/listings/${id}`, { status: btn.dataset.act });
          toast("Статус обновлён");
          if (document.getElementById("tab-review").classList.contains("active")) loadReview();
          else loadFeed();
        } catch (e) { toast(e.message, true); }
      });
    });
    const note = card.querySelector("[data-note]");
    if (note) {
      note.addEventListener("blur", async () => {
        try { await api("PATCH", `/api/listings/${id}`, { note: note.value }); }
        catch (e) { toast(e.message, true); }
      });
    }
  });
}

// ---------- feed ----------
async function loadFeed() {
  const status = document.getElementById("filter-status").value;
  const sort = document.getElementById("sort").value;
  const q = document.getElementById("search").value.trim();
  const params = new URLSearchParams({ sort });
  if (status) params.set("status", status);
  if (q) params.set("q", q);
  const feed = document.getElementById("feed");
  feed.innerHTML = "<div class='empty'>Загрузка…</div>";
  try {
    const items = await api("GET", `/api/listings?${params.toString()}`);
    if (!items.length) {
      feed.innerHTML = "<div class='empty'>Пока пусто. Создайте фильтр и запустите поиск или импортируйте ссылки.</div>";
      return;
    }
    feed.innerHTML = items.map(cardHtml).join("");
    bindCardActions(feed);
  } catch (e) { feed.innerHTML = `<div class='empty'>${esc(e.message)}</div>`; }
}

document.getElementById("search").addEventListener("input", debounce(loadFeed, 300));
document.getElementById("filter-status").addEventListener("change", loadFeed);
document.getElementById("sort").addEventListener("change", loadFeed);

// ---------- review ----------
async function loadReview() {
  const box = document.getElementById("review");
  box.innerHTML = "<div class='empty'>Загрузка…</div>";
  try {
    const items = await api("GET", "/api/listings?status=new&sort=score");
    document.getElementById("review-count").textContent =
      items.length ? `К проверке: ${items.length}` : "";
    if (!items.length) {
      box.innerHTML = "<div class='empty'>Всё проверено 🎉 Новых лотов нет.</div>";
      return;
    }
    box.innerHTML = items.map(cardHtml).join("");
    bindCardActions(box);
  } catch (e) { box.innerHTML = `<div class='empty'>${esc(e.message)}</div>`; }
}

// ---------- filters ----------
async function loadFilters() {
  const box = document.getElementById("filters");
  box.innerHTML = "<div class='empty'>Загрузка…</div>";
  try {
    filtersCache = await api("GET", "/api/filters");
    if (!filtersCache.length) {
      box.innerHTML = "<div class='empty'>Фильтров нет. Создайте первый — он задаёт, какие бренды/цены искать.</div>";
      return;
    }
    box.innerHTML = filtersCache.map(filterCardHtml).join("");
    bindFilterActions(box);
  } catch (e) { box.innerHTML = `<div class='empty'>${esc(e.message)}</div>`; }
}

function filterCardHtml(f) {
  const tags = [];
  if (f.brands) tags.push(`<span class="tag">Бренды: ${esc(f.brands)}</span>`);
  if (f.include_keywords) tags.push(`<span class="tag">+ ${esc(f.include_keywords)}</span>`);
  if (f.exclude_keywords) tags.push(`<span class="tag">− ${esc(f.exclude_keywords)}</span>`);
  if (f.max_price) tags.push(`<span class="tag">до ${fmtPrice(f.max_price)}</span>`);
  if (f.min_price) tags.push(`<span class="tag">от ${fmtPrice(f.min_price)}</span>`);
  if (f.size) tags.push(`<span class="tag">размер ${esc(f.size)}</span>`);
  if (f.region) tags.push(`<span class="tag">регион: ${esc(f.region)}</span>`);
  if (f.condition && f.condition !== "any")
    tags.push(`<span class="tag">${f.condition === "new" ? "только новое" : "только б/у"}</span>`);
  const enabled = f.enabled ? "" : " (выкл.)";
  const lastRun = f.last_run_at
    ? `<div class="muted" style="margin-top:6px;font-size:12px">Последний запуск: ${esc(f.last_run_at)} · найдено ${f.last_run_found}</div>`
    : `<div class="muted" style="margin-top:6px;font-size:12px">Ещё не запускался</div>`;
  return `
  <div class="filter-card" data-id="${f.id}">
    <h3>${esc(f.name)}${enabled}</h3>
    <div class="ftags">${tags.join("") || "<span class='muted'>без условий</span>"}</div>
    ${lastRun}
    <div class="factions">
      <button class="btn sm primary" data-run="${f.id}">▶ Запустить поиск</button>
      <button class="btn sm" data-edit="${f.id}">Изменить</button>
      <button class="btn sm red" data-del="${f.id}">Удалить</button>
    </div>
  </div>`;
}

function bindFilterActions(box) {
  box.querySelectorAll("[data-run]").forEach((b) =>
    b.addEventListener("click", () => runFilter(b.dataset.run)));
  box.querySelectorAll("[data-edit]").forEach((b) =>
    b.addEventListener("click", () => openFilterModal(b.dataset.edit)));
  box.querySelectorAll("[data-del]").forEach((b) =>
    b.addEventListener("click", async () => {
      if (!confirm("Удалить фильтр?")) return;
      try { await api("DELETE", `/api/filters/${b.dataset.del}`); toast("Удалено"); loadFilters(); }
      catch (e) { toast(e.message, true); }
    }));
}

async function runFilter(id) {
  const btn = document.querySelector(`[data-run="${id}"]`);
  const old = btn.textContent;
  btn.textContent = "…идёт поиск";
  btn.disabled = true;
  try {
    const r = await api("POST", `/api/filters/${id}/run`);
    let msg = `«${r.filter}»: найдено ${r.found}, добавлено ${r.stored}`;
    if (r.warnings.length) msg += "\n⚠ " + r.warnings.join(" ");
    toast(msg);
    loadFeed();
  } catch (e) { toast(e.message, true); }
  finally { btn.textContent = old; btn.disabled = false; }
}

// ---------- filter modal ----------
const modal = document.getElementById("filter-modal");
document.getElementById("new-filter").addEventListener("click", () => openFilterModal());
document.getElementById("filter-cancel").addEventListener("click", () => modal.classList.add("hidden"));

function openFilterModal(id) {
  const f = id ? filtersCache.find((x) => String(x.id) === String(id)) : null;
  document.getElementById("filter-modal-title").textContent = f ? "Изменить фильтр" : "Новый фильтр";
  document.getElementById("f-id").value = f ? f.id : "";
  document.getElementById("f-name").value = f ? f.name : "";
  document.getElementById("f-brands").value = f ? f.brands : "";
  document.getElementById("f-inc").value = f ? f.include_keywords : "";
  document.getElementById("f-exc").value = f ? f.exclude_keywords : "";
  document.getElementById("f-min").value = f && f.min_price != null ? f.min_price : "";
  document.getElementById("f-max").value = f && f.max_price != null ? f.max_price : "";
  document.getElementById("f-size").value = f ? f.size : "";
  document.getElementById("f-region").value = f ? f.region : "";
  document.getElementById("f-cond").value = f ? f.condition : "any";
  modal.classList.remove("hidden");
}

document.getElementById("filter-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const id = document.getElementById("f-id").value;
  const payload = {
    name: document.getElementById("f-name").value.trim(),
    brands: document.getElementById("f-brands").value.trim(),
    include_keywords: document.getElementById("f-inc").value.trim(),
    exclude_keywords: document.getElementById("f-exc").value.trim(),
    min_price: numOrNull("f-min"),
    max_price: numOrNull("f-max"),
    size: document.getElementById("f-size").value.trim(),
    region: document.getElementById("f-region").value.trim(),
    condition: document.getElementById("f-cond").value,
  };
  try {
    if (id) await api("PUT", `/api/filters/${id}`, payload);
    else await api("POST", "/api/filters", payload);
    modal.classList.add("hidden");
    toast("Сохранено");
    loadFilters();
  } catch (e) { toast(e.message, true); }
});

function numOrNull(el) {
  const v = document.getElementById(el).value;
  return v === "" ? null : Number(v);
}

// ---------- import ----------
document.getElementById("import-btn").addEventListener("click", async () => {
  const text = document.getElementById("import-text").value;
  const btn = document.getElementById("import-btn");
  btn.disabled = true; btn.textContent = "Импорт…";
  try {
    const r = await api("POST", "/api/import", { text });
    let msg = `Добавлено: ${r.inserted}`;
    if (r.warnings.length) msg += "\n⚠ " + r.warnings.join(" ");
    document.getElementById("import-result").innerHTML =
      `<div class="ok">${esc("Добавлено: " + r.inserted)}</div>` +
      (r.warnings.length ? `<div class="warn">${esc(r.warnings.join("; "))}</div>` : "");
    toast(msg);
    loadFeed();
  } catch (e) { toast(e.message, true); }
  finally { btn.disabled = false; btn.textContent = "Импортировать"; }
});

document.getElementById("seed-btn").addEventListener("click", async () => {
  try {
    const r = await api("POST", "/api/seed-demo");
    toast(`Демо-данные загружены: ${r.inserted}`);
    loadFeed();
  } catch (e) { toast(e.message, true); }
});

// ---------- stats ----------
async function loadStats() {
  const box = document.getElementById("stats");
  box.innerHTML = "<div class='empty'>Загрузка…</div>";
  try {
    const s = await api("GET", "/api/stats");
    const byStatus = s.by_status || {};
    const rows = Object.entries(byStatus).map(([k, v]) =>
      `<div class="row"><span>${STATUS_LABEL[k] || k}</span><b>${v}</b></div>`).join("");
    box.innerHTML = `
      <div class="stat-card"><div class="num">${s.total}</div><div class="lbl">Всего лотов</div></div>
      <div class="stat-card"><div class="num">${s.filters}</div><div class="lbl">Фильтров</div></div>
      <div class="stat-card"><div class="num">${s.avg_score}</div><div class="lbl">Средняя оценка</div></div>
      <div class="stat-card"><div class="num">${fmtPrice(s.bought_sum)}</div><div class="lbl">Потрачено (куплено)</div></div>
      <div class="stat-card" style="grid-column:1/-1">
        <div class="lbl" style="margin-bottom:8px">По статусам</div>
        <div class="stat-bar">${rows || "<span class='muted'>нет данных</span>"}</div>
      </div>`;
  } catch (e) { box.innerHTML = `<div class='empty'>${esc(e.message)}</div>`; }
}

// ---------- photo search ----------
async function loadPhoto() {
  // заполняем список фильтров
  const sel = document.getElementById("photo-filter");
  try {
    const fs = await api("GET", "/api/filters");
    sel.innerHTML = '<option value="">Все лоты</option>' +
      fs.map((f) => `<option value="${f.id}">${esc(f.name)}</option>`).join("");
  } catch (e) { /* ignore */ }
}

document.getElementById("photo-threshold").addEventListener("input", (e) => {
  document.getElementById("photo-threshold-val").textContent = e.target.value;
});

document.getElementById("photo-search-btn").addEventListener("click", photoSearch);

// Одним кликом: подгружаем локальный пример-фото (/sample/1) и сразу ищем похожее
document.getElementById("photo-example").addEventListener("click", async () => {
  try {
    const res = await fetch("/sample/1");
    const blob = await res.blob();
    const file = new File([blob], "sample.png", { type: "image/png" });
    const dt = new DataTransfer();
    dt.items.add(file);
    const input = document.getElementById("photo-file");
    input.files = dt.files;
    const prev = document.getElementById("photo-preview");
    prev.src = URL.createObjectURL(blob);
    prev.classList.remove("hidden");
    await photoSearch();
  } catch (e) { toast("Не удалось загрузить пример: " + e.message, true); }
});

document.getElementById("recompute-btn").addEventListener("click", async () => {
  const btn = document.getElementById("recompute-btn");
  btn.disabled = true; btn.textContent = "Считаем…";
  try {
    const r = await api("POST", "/api/recompute-hashes");
    toast(`Хешей дозагружено: ${r.done}, осталось без фото: ${r.remaining}`);
  } catch (e) { toast(e.message, true); }
  finally { btn.disabled = false; btn.textContent = "Пересчитать хеши"; }
});

async function photoSearch() {
  const btn = document.getElementById("photo-search-btn");
  const fileInput = document.getElementById("photo-file");
  const url = document.getElementById("photo-url").value.trim();
  const threshold = document.getElementById("photo-threshold").value;
  const fid = document.getElementById("photo-filter").value;

  if (!fileInput.files.length && !url) {
    toast("Загрузите фото или вставьте ссылку", true);
    return;
  }

  const fd = new FormData();
  if (fileInput.files.length) fd.append("file", fileInput.files[0]);
  if (url) fd.append("image_url", url);
  fd.append("threshold", threshold);
  if (fid) fd.append("filter_id", fid);

  btn.disabled = true; btn.textContent = "Ищем…";
  document.getElementById("photo-result").innerHTML = "<span class='muted'>Сравниваем с фото лотов…</span>";
  try {
    const res = await fetch("/api/photo-search", { method: "POST", body: fd });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "ошибка");
    const box = document.getElementById("photo-cards");
    document.getElementById("photo-result").innerHTML =
      `<span class="ok">Проверено фото: ${data.scanned}, найдено похожих: ${data.count} (порог ${data.threshold})</span>`;
    if (!data.matches.length) {
      box.innerHTML = "<div class='empty'>Похожих лотов не найдено. Импортируйте больше объявлений с фото или ослабьте порог.</div>";
      return;
    }
    box.innerHTML = data.matches.map(photoCardHtml).join("");
    bindCardActions(box);
  } catch (e) { toast(e.message, true); document.getElementById("photo-result").innerHTML = ""; }
  finally { btn.disabled = false; btn.textContent = "Искать похожее"; }
}

function photoCardHtml(m) {
  const l = m.listing;
  const simLine =
    `<div class="meta"><span class="brand-badge" style="background:#143a2a;color:#9fffd0">` +
    `Похожесть ${m.similarity}% · расстояние ${m.distance}</span></div>`;
  let html = cardHtml(l);
  return html.replace('<div class="body">', `<div class="body">${simLine}`);
}

// ---------- settings ----------
async function loadSettings() {
  try {
    const s = await api("GET", "/api/settings");
    document.getElementById("set-region").value = s.region || "";
    document.getElementById("set-pages").value = s.max_pages || 2;
    document.getElementById("set-dmin").value = s.delay_min ?? 2;
    document.getElementById("set-dmax").value = s.delay_max ?? 5;
    document.getElementById("set-proxies").value = (s.proxies || []).join("\n");
    document.getElementById("set-playwright").checked = !!s.use_playwright;
    document.getElementById("set-autoscan").checked = !!s.auto_scan;
    document.getElementById("set-interval").value = s.scan_interval_min ?? 5;
    document.getElementById("set-demostream").checked = !!s.demo_stream;
  } catch (e) { toast(e.message, true); }
}

document.getElementById("save-settings").addEventListener("click", async () => {
  const payload = {
    region: document.getElementById("set-region").value.trim(),
    max_pages: Number(document.getElementById("set-pages").value),
    delay_min: Number(document.getElementById("set-dmin").value),
    delay_max: Number(document.getElementById("set-dmax").value),
    use_playwright: document.getElementById("set-playwright").checked,
    auto_scan: document.getElementById("set-autoscan").checked,
    scan_interval_min: Number(document.getElementById("set-interval").value),
    demo_stream: document.getElementById("set-demostream").checked,
    proxies: document.getElementById("set-proxies").value.split("\n").map((x) => x.trim()).filter(Boolean),
  };
  try {
    await api("POST", "/api/settings", payload);
    toast("Настройки сохранены");
    loadScanStatus();
  } catch (e) { toast(e.message, true); }
});

document.getElementById("test-proxies").addEventListener("click", async () => {
  const box = document.getElementById("proxy-result");
  box.innerHTML = "<span class='muted'>Проверяем прокси…</span>";
  try {
    const r = await api("POST", "/api/test-proxies");
    if (!r.results.length) { box.innerHTML = "<span class='warn'>Прокси не заданы</span>"; return; }
    box.innerHTML = r.results.map((x) =>
      `<div class="${x.ok ? "ok" : "warn"}">${esc(x.proxy)} → ${x.ok ? "OK (" + x.status + ")" : "FAIL " + (x.error || "")}</div>`
    ).join("");
  } catch (e) { toast(e.message, true); }
});

// ---------- live / scan ----------
async function loadScanStatus() {
  const el = document.getElementById("scan-status");
  if (!el) return;
  try {
    const s = await api("GET", "/api/scan/status");
    const avito = s.avito_reachable
      ? '<span class="dot ok"></span> Avito доступен'
      : '<span class="dot bad"></span> Avito недоступен';
    const demo = s.demo_stream ? " · демо-поток вкл" : "";
    const auto = s.auto_scan ? `авто-скан ${s.scan_interval_min}м` : "авто-скан выкл";
    const last = s.last_scan_at ? ` · последний: ${s.last_scan_at}` : "";
    el.innerHTML = `${avito} · ${auto}${demo}${last}`;
  } catch (e) { /* ignore */ }
}

async function runAllFilters() {
  const btn = document.getElementById("run-all");
  btn.disabled = true; btn.textContent = "Сканируем…";
  try {
    const r = await api("POST", "/api/scan/now");
    if (r.skipped) {
      toast("Сканирование уже выполняется");
    } else {
      let msg = `Прогон: фильтров ${r.filters_run}, найдено ${r.found}`;
      if (r.demo_added) msg += `, демо +${r.demo_added}`;
      if (r.new_in_feed != null) msg += `, новых в ленте ${r.new_in_feed}`;
      toast(msg);
    }
    loadFeed(); loadScanStatus();
  } catch (e) { toast(e.message, true); }
  finally { btn.disabled = false; btn.textContent = "↻ Все фильтры"; }
}

function exportCsv() {
  window.location.href = "/api/export/listings.csv";
}

document.getElementById("photo-file").addEventListener("change", (e) => {
  const f = e.target.files[0];
  const prev = document.getElementById("photo-preview");
  if (!f) { prev.classList.add("hidden"); return; }
  const reader = new FileReader();
  reader.onload = (ev) => { prev.src = ev.target.result; prev.classList.remove("hidden"); };
  reader.readAsDataURL(f);
});

document.getElementById("run-all").addEventListener("click", runAllFilters);
document.getElementById("export-csv").addEventListener("click", exportCsv);

// ---------- util ----------
function debounce(fn, ms) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

// initial
loadFeed();
loadScanStatus();
setInterval(loadScanStatus, 30000);
