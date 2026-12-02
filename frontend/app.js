"use strict";

const STATUS_LABEL = {
  new: "Новое",
  authentic: "Подлинное",
  fake: "Подделка",
  bought: "Куплено",
  skipped: "Пропущено",
};

const TYPE_LABEL = {
  both: "👕+👟 Одежда и обувь",
  clothing: "👕 Только одежда",
  footwear: "👟 Только обувь",
};

const PRESETS = {
  mix: {
    query: "Stone Island, Carhartt, New Balance, Nike",
    type: "both",
    max: "12000",
  },
  clothing: {
    query: "Stone Island куртка, Carhartt толстовка, Ralph Lauren свитер, CP Company",
    type: "clothing",
    max: "13000",
  },
  footwear: {
    query: "New Balance кроссовки, Nike Air, Salomon кроссовки, Asics",
    type: "footwear",
    max: "10000",
  },
  gorp: {
    query: "Arc'teryx, The North Face, Salomon, Patagonia",
    type: "both",
    max: "15000",
  },
  lux: {
    query: "Prada, Balenciaga, Maison Margiela, Rick Owens",
    type: "both",
    max: "25000",
  },
};

let filtersCache = [];
let activeCategory = "";

// ---------- Утилиты ----------
async function api(method, path, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  if (!res.ok) {
    let msg = `Ошибка HTTP ${res.status}`;
    try {
      const data = await res.json();
      msg = data.detail || msg;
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
  toast._t = setTimeout(() => t.classList.add("hidden"), 3800);
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
  );
}

function scoreColor(s) {
  if (s >= 75) return "var(--green)";
  if (s >= 50) return "var(--yellow)";
  return "#93c5fd";
}

function fmtPrice(p) {
  if (p == null) return "—";
  return new Intl.NumberFormat("ru-RU").format(p) + " ₽";
}

function debounce(fn, ms) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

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
    refreshCounters();
  } else if (tab === "review") {
    loadReview();
  } else if (tab === "filters") {
    loadFilters();
  } else if (tab === "photo") {
    loadPhotoTab();
  } else if (tab === "settings") {
    loadSettings();
  } else if (tab === "stats") {
    loadStats();
  }
}

async function refreshCounters() {
  try {
    const [st, sc] = await Promise.all([
      api("GET", "/api/stats"),
      api("GET", "/api/scan/status"),
    ]);
    document.getElementById("badge-total").textContent = st.total ?? 0;
    document.getElementById("badge-review").textContent = st.new_to_review ?? 0;

    const side = document.getElementById("side-status");
    if (sc.running) {
      side.textContent = "⏳ Идёт сканирование Avito…";
    } else if (sc.last_scan_at) {
      const eng = sc.last_engine && sc.last_engine.startsWith("browser") ? "Браузер" : "Chrome TLS";
      side.textContent = `Последний скан: +${sc.last_found} лотов (${eng})`;
    } else {
      side.textContent = sc.has_cookies
        ? "🟢 Куки Avito активны · готов к скану"
        : "Готов к ручному сканированию";
    }
  } catch (_) {}
}

// ---------- Карточка объявления ----------
function cardHtml(l) {
  const img = l.image_url
    ? `<img src="${esc(l.image_url)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.style.display='none'" />`
    : `<span>Нет фото</span>`;

  let catBadge = "";
  if (l.category === "clothing") {
    catBadge = `<span class="cat-badge cat-clothing">👕 Одежда</span>`;
  } else if (l.category === "footwear") {
    catBadge = `<span class="cat-badge cat-footwear">👟 Обувь</span>`;
  }

  const brand = l.brand ? `<span class="brand-badge">${esc(l.brand)}</span>` : "";
  const size = l.size ? `<span class="size-badge">${esc(l.size)}</span>` : "";
  const status = l.status || "new";
  const locParts = [l.location, l.posted_at].filter(Boolean).join(" · ");
  const desc = l.description
    ? `<div class="desc-snippet">${esc(l.description)}</div>`
    : "";
  const reasons = (l.reasons || []).slice(0, 4).map((r) => `<li>${esc(r)}</li>`).join("");

  const titleEl = l.url
    ? `<a class="title-link" href="${esc(l.url)}" target="_blank" rel="noopener">${esc(l.title || "Объявление Avito")} ↗</a>`
    : `<div class="title-link">${esc(l.title || "(без названия)")}</div>`;

  return `
  <article class="card" data-id="${l.id}">
    <div class="thumb">
      ${img}
      ${catBadge}
      <span class="score-badge" style="color:${scoreColor(l.score)}" title="Оценка ресейл-выгоды">${l.score}</span>
    </div>
    <div class="body">
      ${titleEl}
      <div class="meta-row">
        <span class="price">${fmtPrice(l.price)}</span>
        ${brand}
        ${size}
      </div>
      <div class="meta-row">
        <span class="status-pill status-${status}">${STATUS_LABEL[status] || status}</span>
        ${locParts ? `<span class="loc-line">${esc(locParts)}</span>` : ""}
      </div>
      ${desc}
      ${reasons ? `<ul class="reasons">${reasons}</ul>` : ""}
      <input class="note-input" type="text" placeholder="Заметка (бирки, замеры, торг…)" value="${esc(l.note)}" data-note="${l.id}" />
      <div class="card-actions">
        <button type="button" class="btn sm green ${status === "authentic" ? "is-active" : ""}" data-act="authentic">✓ Ориг</button>
        <button type="button" class="btn sm red ${status === "fake" ? "is-active" : ""}" data-act="fake">✕ Паль</button>
        <button type="button" class="btn sm purple ${status === "bought" ? "is-active" : ""}" data-act="bought">Куплено</button>
        <button type="button" class="btn sm ${status === "skipped" ? "is-active" : ""}" data-act="skipped">Скип</button>
      </div>
    </div>
  </article>`;
}

function bindCardActions(root) {
  root.querySelectorAll(".card").forEach((card) => {
    const id = card.dataset.id;
    card.querySelectorAll("[data-act]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api("PATCH", `/api/listings/${id}`, { status: btn.dataset.act });
          toast(`Статус: ${STATUS_LABEL[btn.dataset.act]}`);
          refreshCounters();
          if (document.getElementById("tab-review").classList.contains("active")) {
            loadReview();
          } else {
            loadFeed();
          }
        } catch (e) {
          toast(e.message, true);
        }
      });
    });
    const note = card.querySelector("[data-note]");
    if (note) {
      note.addEventListener("change", async () => {
        try {
          await api("PATCH", `/api/listings/${id}`, { note: note.value });
          toast("Заметка сохранена");
        } catch (e) {
          toast(e.message, true);
        }
      });
    }
  });
}

// ---------- Ручной скан Avito ----------
document.querySelectorAll("[data-preset]").forEach((chip) => {
  chip.addEventListener("click", () => {
    const p = PRESETS[chip.dataset.preset];
    if (!p) return;
    document.getElementById("m-query").value = p.query;
    document.getElementById("m-type").value = p.type;
    document.getElementById("m-max").value = p.max;
    toast("Подставлен шаблон — нажмите «Запустить ручной скан Avito»");
  });
});

function renderScanReport(r) {
  const box = document.getElementById("scan-report");
  box.classList.remove("hidden", "blocked");
  if (r.blocked) box.classList.add("blocked");

  const engLabel = (r.engine || "").startsWith("browser")
    ? `Браузер (${r.engine.replace("browser:", "")})`
    : "Chrome TLS";

  const metrics = `
    <div class="report-metrics">
      <span class="metric-pill">Карточек с Avito: <b>${r.raw_found ?? 0}</b></span>
      <span class="metric-pill">Отсеяно мусора/реплик: <b>${r.junk_filtered ?? 0}</b></span>
      <span class="metric-pill">Сохранено годных: <b>${r.stored ?? 0}</b></span>
      <span class="metric-pill">👕 Одежда: <b>${r.clothing_count ?? 0}</b></span>
      <span class="metric-pill">👟 Обувь: <b>${r.footwear_count ?? 0}</b></span>
      <span class="muted">Движок: ${esc(engLabel)}</span>
    </div>
  `;

  let warnHtml = "";
  if (r.warnings && r.warnings.length) {
    warnHtml = `<div class="muted" style="color:#fcd34d">⚠️ ${esc(r.warnings.join(" "))}</div>`;
  }
  if (r.blocked) {
    warnHtml += `
      <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:4px">
        <button type="button" class="btn sm warn-outline" id="report-unlock-btn">
          🔓 Открыть браузер Edge/Chrome и пройти капчу
        </button>
        <span class="muted">После разового прохождения куки сохранятся автоматически.</span>
      </div>
    `;
  }

  box.innerHTML = metrics + warnHtml;
  const unlockBtn = document.getElementById("report-unlock-btn");
  if (unlockBtn) unlockBtn.addEventListener("click", triggerBrowserUnlock);
}

document.getElementById("manual-scan-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = document.getElementById("manual-scan-btn");
  const hint = document.getElementById("scan-live-hint");
  const payload = {
    query: document.getElementById("m-query").value.trim(),
    item_type: document.getElementById("m-type").value,
    region: document.getElementById("m-region").value,
    min_price: valOrNull("m-min"),
    max_price: valOrNull("m-max"),
    size: document.getElementById("m-size").value.trim(),
    exclude_keywords: document.getElementById("m-exc").value.trim(),
    sort_avito: document.getElementById("m-sort").value,
    pages: Number(document.getElementById("m-pages").value) || 1,
  };

  btn.disabled = true;
  btn.textContent = "⏳ Сканируем Avito…";
  hint.textContent = "Загружаем выдачу Avito и фильтруем объявления (обычно 3–15 сек)…";

  try {
    const r = await api("POST", "/api/scan/manual", payload);
    if (r.skipped) {
      toast(r.message || "Скан уже идёт");
    } else {
      renderScanReport(r);
      toast(`Готово: +${r.stored} объявлений (👕 ${r.clothing_count}, 👟 ${r.footwear_count})`);
      await loadFeed();
      await refreshCounters();
    }
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "🔍 Запустить ручной скан Avito";
    hint.textContent = "Анти-мусор активен: реплики, патчи, коробки и размерные ряды отсекаются";
  }
});

document.getElementById("save-as-filter-btn").addEventListener("click", async () => {
  const q = document.getElementById("m-query").value.trim();
  const itemType = document.getElementById("m-type").value;
  const name = q
    ? `${q.slice(0, 38)} (${itemType === "clothing" ? "одежда" : itemType === "footwear" ? "обувь" : "всё"})`
    : "Авто-подборка брендов (одежда и обувь)";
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
    condition: "any",
    enabled: true,
  };
  try {
    await api("POST", "/api/filters", payload);
    toast(`Фильтр «${name}» сохранён!`);
  } catch (e) {
    toast(e.message, true);
  }
});

async function runAllSavedFilters(triggerBtn) {
  const oldText = triggerBtn.textContent;
  triggerBtn.disabled = true;
  triggerBtn.textContent = "⏳ Сканируем…";
  try {
    const r = await api("POST", "/api/scan/now");
    if (r.skipped) {
      toast(r.message || "Сканирование уже идёт");
    } else {
      renderScanReport(r);
      toast(`Проверено фильтров: ${r.filters_run}, сохранено: ${r.stored}`);
      await loadFeed();
      await refreshCounters();
      if (document.getElementById("tab-filters").classList.contains("active")) {
        loadFilters();
      }
    }
  } catch (e) {
    toast(e.message, true);
  } finally {
    triggerBtn.disabled = false;
    triggerBtn.textContent = oldText;
  }
}

document.getElementById("run-all-filters").addEventListener("click", (e) => runAllSavedFilters(e.currentTarget));
document.getElementById("run-filters-tab").addEventListener("click", (e) => runAllSavedFilters(e.currentTarget));

async function triggerBrowserUnlock() {
  toast("Открываем браузер Edge/Chrome… Если появится капча Avito — пройдите её, окно закроется само.");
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

// ---------- Лента объявлений ----------
document.querySelectorAll("#cat-tabs .seg-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#cat-tabs .seg-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    activeCategory = btn.dataset.cat || "";
    loadFeed();
  });
});

async function loadFeed() {
  const status = document.getElementById("filter-status").value;
  const sort = document.getElementById("sort").value;
  const q = document.getElementById("search").value.trim();

  const params = new URLSearchParams({ sort });
  if (status) params.set("status", status);
  if (activeCategory) params.set("category", activeCategory);
  if (q) params.set("q", q);

  const feed = document.getElementById("feed");
  try {
    const items = await api("GET", `/api/listings?${params.toString()}`);
    if (!items.length) {
      feed.innerHTML = `
        <div class="empty">
          Объявлений пока нет. Выберите быстрый шаблон выше или введите бренд и нажмите
          <b>«🔍 Запустить ручной скан Avito»</b>.
        </div>`;
      return;
    }
    feed.innerHTML = items.map(cardHtml).join("");
    bindCardActions(feed);
  } catch (e) {
    feed.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

document.getElementById("search").addEventListener("input", debounce(loadFeed, 280));
document.getElementById("filter-status").addEventListener("change", loadFeed);
document.getElementById("sort").addEventListener("change", loadFeed);

document.getElementById("export-csv").addEventListener("click", () => {
  window.location.href = "/api/export/listings.csv";
});

document.getElementById("clear-feed").addEventListener("click", async () => {
  const st = document.getElementById("filter-status").value;
  const label = st ? `все объявления со статусом «${STATUS_LABEL[st]}»` : "всю ленту объявлений";
  if (!confirm(`Удалить ${label}?`)) return;
  try {
    const url = st ? `/api/listings?status=${encodeURIComponent(st)}` : "/api/listings";
    const r = await api("DELETE", url);
    toast(`Удалено объявлений: ${r.deleted}`);
    loadFeed();
    refreshCounters();
  } catch (e) {
    toast(e.message, true);
  }
});

// ---------- Проверка подлинности ----------
async function loadReview() {
  const box = document.getElementById("review");
  try {
    const items = await api("GET", "/api/listings?status=new&sort=score");
    document.getElementById("review-count").textContent = `К проверке: ${items.length}`;
    if (!items.length) {
      box.innerHTML = `<div class="empty">Все найденные лоты проверены. Запустите новый скан на первой вкладке!</div>`;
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
  const tags = [];
  tags.push(`<span class="tag">${esc(TYPE_LABEL[f.item_type] || TYPE_LABEL.both)}</span>`);
  if (f.brands) tags.push(`<span class="tag">Бренды: ${esc(f.brands)}</span>`);
  if (f.include_keywords) tags.push(`<span class="tag">+ ${esc(f.include_keywords)}</span>`);
  if (f.exclude_keywords) tags.push(`<span class="tag">− ${esc(f.exclude_keywords)}</span>`);
  if (f.min_price) tags.push(`<span class="tag">от ${fmtPrice(f.min_price)}</span>`);
  if (f.max_price) tags.push(`<span class="tag">до ${fmtPrice(f.max_price)}</span>`);
  if (f.size) tags.push(`<span class="tag">р-р: ${esc(f.size)}</span>`);
  if (f.region) tags.push(`<span class="tag">регион: ${esc(f.region)}</span>`);

  const lastRun = f.last_run_at
    ? `Последний скан: ${esc(f.last_run_at)} · сохранено ${f.last_run_found}`
    : "Ещё не запускался";

  return `
  <div class="filter-card" data-id="${f.id}">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
      <h3>${esc(f.name)}</h3>
      <span class="status-pill ${f.enabled ? "status-authentic" : "status-skipped"}">
        ${f.enabled ? "Включён" : "Выкл"}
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
    b.addEventListener("click", () => runSingleFilter(b.dataset.run, b))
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

async function runSingleFilter(id, btn) {
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = "⏳ Скан…";
  try {
    const r = await api("POST", `/api/filters/${id}/run`);
    toast(`«${r.filter}»: сохранено ${r.stored} (👕 ${r.clothing_count}, 👟 ${r.footwear_count}), отсеяно ${r.junk_filtered}`);
    loadFilters();
    refreshCounters();
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
}

// Модалка фильтра
const modal = document.getElementById("filter-modal");
document.getElementById("new-filter").addEventListener("click", () => openFilterModal());
document.getElementById("filter-cancel").addEventListener("click", () => modal.classList.add("hidden"));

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
  modal.classList.remove("hidden");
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
  };
  try {
    if (id) await api("PUT", `/api/filters/${id}`, payload);
    else await api("POST", "/api/filters", payload);
    modal.classList.add("hidden");
    toast("Фильтр сохранён");
    loadFilters();
  } catch (err) {
    toast(err.message, true);
  }
});

function valOrNull(elId) {
  const v = document.getElementById(elId).value.trim();
  return v === "" ? null : Number(v);
}

// ---------- Поиск по фото ----------
async function loadPhotoTab() {
  const sel = document.getElementById("photo-filter");
  try {
    const fs = await api("GET", "/api/filters");
    sel.innerHTML =
      '<option value="">Все собранные лоты</option>' +
      fs.map((f) => `<option value="${f.id}">${esc(f.name)}</option>`).join("");
  } catch (_) {}
}

document.getElementById("photo-threshold").addEventListener("input", (e) => {
  document.getElementById("photo-threshold-val").textContent = e.target.value;
});

document.getElementById("photo-file").addEventListener("change", (e) => {
  const f = e.target.files[0];
  const prev = document.getElementById("photo-preview");
  if (!f) {
    prev.classList.add("hidden");
    return;
  }
  const reader = new FileReader();
  reader.onload = (ev) => {
    prev.src = ev.target.result;
    prev.classList.remove("hidden");
  };
  reader.readAsDataURL(f);
});

document.getElementById("photo-search-btn").addEventListener("click", async () => {
  const btn = document.getElementById("photo-search-btn");
  const fileInput = document.getElementById("photo-file");
  const url = document.getElementById("photo-url").value.trim();
  const threshold = document.getElementById("photo-threshold").value;
  const fid = document.getElementById("photo-filter").value;

  if (!fileInput.files.length && !url) {
    toast("Выберите файл фотографии или укажите ссылку", true);
    return;
  }

  const fd = new FormData();
  if (fileInput.files.length) fd.append("file", fileInput.files[0]);
  if (url) fd.append("image_url", url);
  fd.append("threshold", threshold);
  if (fid) fd.append("filter_id", fid);

  btn.disabled = true;
  btn.textContent = "⏳ Сравниваем фото…";
  document.getElementById("photo-result").innerHTML = `<span class="muted">Скачиваем и сравниваем хеши фотографий…</span>`;

  try {
    const res = await fetch("/api/photo-search", { method: "POST", body: fd });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Ошибка поиска");
    document.getElementById("photo-result").innerHTML =
      `<span class="ok">Проверено объявлений с фото: ${data.scanned} · Найдено совпадений: ${data.count}</span>`;
    const box = document.getElementById("photo-cards");
    if (!data.matches.length) {
      box.innerHTML = `<div class="empty">Похожих вещей среди собранных лотов не найдено. Сначала просканируйте Avito по нужным брендам или увеличьте порог.</div>`;
      return;
    }
    box.innerHTML = data.matches.map((m) => {
      const badge = `<div class="meta-row"><span class="status-pill status-authentic">Сходство ${m.similarity}% · dist ${m.distance}</span></div>`;
      return cardHtml(m.listing).replace('<div class="body">', `<div class="body">${badge}`);
    }).join("");
    bindCardActions(box);
  } catch (e) {
    toast(e.message, true);
    document.getElementById("photo-result").innerHTML = "";
  } finally {
    btn.disabled = false;
    btn.textContent = "🔍 Искать похожие объявления";
  }
});

document.getElementById("recompute-btn").addEventListener("click", async () => {
  const btn = document.getElementById("recompute-btn");
  btn.disabled = true;
  btn.textContent = "⏳ Считаем хеши…";
  try {
    const r = await api("POST", "/api/recompute-hashes");
    toast(`Готово: обработано ${r.done} фото, осталось ${r.remaining}`);
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "🔄 Досчитать хеши фото у лотов";
  }
});

// ---------- Импорт ----------
document.getElementById("import-btn").addEventListener("click", async () => {
  const text = document.getElementById("import-text").value;
  const btn = document.getElementById("import-btn");
  btn.disabled = true;
  btn.textContent = "⏳ Загружаем с Avito…";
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
    btn.textContent = "⬇️ Загрузить и оценить";
  }
});

// ---------- Настройки ----------
async function loadSettings() {
  try {
    const s = await api("GET", "/api/settings");
    document.getElementById("set-region").value = s.region || "all";
    document.getElementById("set-pages").value = s.max_pages ?? 2;
    document.getElementById("set-dmin").value = s.delay_min ?? 1.5;
    document.getElementById("set-dmax").value = s.delay_max ?? 3.5;
    document.getElementById("set-engine").value = s.engine_mode || "auto";
    document.getElementById("set-strict").checked = s.strict_junk_filter !== false;
    document.getElementById("set-autoscan").checked = !!s.auto_scan;
    document.getElementById("set-interval").value = s.scan_interval_min ?? 15;
    document.getElementById("set-proxies").value = (s.proxies || []).join("\n");
  } catch (e) {
    toast(e.message, true);
  }
}

document.getElementById("save-settings").addEventListener("click", async () => {
  const payload = {
    region: document.getElementById("set-region").value.trim() || "all",
    max_pages: Number(document.getElementById("set-pages").value) || 2,
    delay_min: Number(document.getElementById("set-dmin").value) || 1.5,
    delay_max: Number(document.getElementById("set-dmax").value) || 3.5,
    engine_mode: document.getElementById("set-engine").value,
    strict_junk_filter: document.getElementById("set-strict").checked,
    auto_scan: document.getElementById("set-autoscan").checked,
    scan_interval_min: Number(document.getElementById("set-interval").value) || 15,
    proxies: document.getElementById("set-proxies").value
      .split("\n")
      .map((x) => x.trim())
      .filter(Boolean),
  };
  try {
    await api("POST", "/api/settings", payload);
    toast("Настройки сохранены");
    refreshCounters();
  } catch (e) {
    toast(e.message, true);
  }
});

document.getElementById("test-proxies").addEventListener("click", async () => {
  const box = document.getElementById("proxy-result");
  box.innerHTML = `<span class="muted">Проверяем прокси…</span>`;
  try {
    const r = await api("POST", "/api/test-proxies");
    if (!r.results.length) {
      box.innerHTML = `<span class="warn">Список прокси пуст (не забудьте нажать «Сохранить настройки»).</span>`;
      return;
    }
    box.innerHTML = r.results
      .map((x) => `<div class="${x.ok ? "ok" : "warn"}">${esc(x.proxy)} → ${x.ok ? "Доступен (HTTP 200)" : "Ошибка: " + esc(x.error || "HTTP " + x.status)}</div>`)
      .join("");
  } catch (e) {
    toast(e.message, true);
  }
});

// ---------- Статистика ----------
async function loadStats() {
  const box = document.getElementById("stats");
  try {
    const s = await api("GET", "/api/stats");
    const byStatus = s.by_status || {};
    const statusRows = Object.entries(byStatus)
      .map(([k, v]) => `<div class="srow"><span>${STATUS_LABEL[k] || k}</span><b>${v}</b></div>`)
      .join("");

    box.innerHTML = `
      <div class="stat-card"><div class="num">${s.total}</div><div class="lbl">Всего лотов в базе</div></div>
      <div class="stat-card"><div class="num" style="color:#93c5fd">👕 ${s.clothing ?? 0}</div><div class="lbl">Одежда</div></div>
      <div class="stat-card"><div class="num" style="color:#5eead4">👟 ${s.footwear ?? 0}</div><div class="lbl">Обувь</div></div>
      <div class="stat-card"><div class="num">${s.avg_score}</div><div class="lbl">Средний балл выгоды</div></div>
      <div class="stat-card"><div class="num">${fmtPrice(s.bought_sum)}</div><div class="lbl">Сумма выкупленного</div></div>
      <div class="stat-card"><div class="num">${s.enabled_filters} / ${s.filters}</div><div class="lbl">Активных фильтров</div></div>
      <div class="stat-card" style="grid-column:1 / -1">
        <div class="lbl">Распределение по статусам проверки</div>
        <div class="stat-bar">${statusRows || `<span class="muted">Пока нет объявлений</span>`}</div>
      </div>
    `;
  } catch (e) {
    box.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

// Старт
loadFeed();
refreshCounters();
setInterval(refreshCounters, 20000);
