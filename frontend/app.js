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

const PRESETS = {
  mix: { query: "Stone Island, Carhartt, New Balance, Nike", type: "both", max: "12000" },
  clothing: { query: "Stone Island куртка, Carhartt толстовка, Ralph Lauren свитер, CP Company", type: "clothing", max: "13000" },
  footwear: { query: "New Balance кроссовки, Nike Air, Salomon кроссовки, Asics", type: "footwear", max: "10000" },
  gorp: { query: "Arc'teryx, The North Face, Salomon, Patagonia", type: "both", max: "15000" },
  casual: { query: "Ralph Lauren, Barbour, Lacoste, Fred Perry", type: "clothing", max: "9000" },
  lux: { query: "Prada, Balenciaga, Maison Margiela, Rick Owens", type: "both", max: "25000" },
};

let filtersCache = [];
let listingsById = new Map();
let activeCategory = "";
let onlyDeliveryFeed = false;
let onlyDropFeed = false;
let activeDealStatus = "watch";
let inspectState = { id: null, imgIdx: 0, images: [] };
let commissionPct = 7.0;
let progressTimer = null;

// ---------- Тема оформления ----------
(function initTheme() {
  const saved = localStorage.getItem("auto_avito_theme") || "dark";
  document.documentElement.setAttribute("data-theme", saved);
  const btn = document.getElementById("theme-toggle");
  btn.textContent = saved === "dark" ? "🌙" : "☀️";
  btn.addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("auto_avito_theme", next);
    btn.textContent = next === "dark" ? "🌙" : "☀️";
  });
})();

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
      const d = await res.json();
      msg = d.detail || msg;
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
  return "#60a5fa";
}

function fmtPrice(p) {
  if (p == null) return "—";
  return new Intl.NumberFormat("ru-RU").format(p) + " ₽";
}

function valOrNull(elId) {
  const v = document.getElementById(elId).value.trim();
  return v === "" ? null : Number(v);
}

function debounce(fn, ms) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

// Закрытие модалок по кнопке, фону и клавише Esc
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
  } else if (tab === "review") {
    loadReview();
  } else if (tab === "deals") {
    loadDeals();
  } else if (tab === "filters") {
    loadFilters();
  } else if (tab === "photo") {
    loadPhotoTab();
  } else if (tab === "logs") {
    loadScanLogs();
  } else if (tab === "settings") {
    loadSettings();
  } else if (tab === "stats") {
    loadStats();
  }
}

async function initBrandsAutocomplete() {
  try {
    const r = await api("GET", "/api/brands");
    const dl = document.getElementById("brands-datalist");
    dl.innerHTML = (r.brands || []).map((b) => `<option value="${esc(b)}"></option>`).join("");
  } catch (_) {}
}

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
    const dealsCount =
      (st.by_status?.watch || 0) +
      (st.by_status?.bought || 0) +
      (st.by_status?.sold || 0);
    document.getElementById("badge-watch").textContent = dealsCount;

    const side = document.getElementById("side-status");
    if (sc.running) {
      side.textContent = `⏳ ${sc.progress_label || "Сканирование…"}`;
    } else if (sc.last_scan_at) {
      const eng = sc.last_engine && sc.last_engine.startsWith("browser") ? "Браузер" : "Chrome TLS";
      side.textContent = `Скан: +${sc.last_found} годных (${eng})`;
    } else {
      side.textContent = sc.has_cookies
        ? "🟢 Куки Avito активны · готов"
        : "Готов к ручному сканированию";
    }
  } catch (_) {}
}

// ---------- Карточка объявления ----------
function rememberListings(items) {
  items.forEach((it) => listingsById.set(String(it.id), it));
}

function cardHtml(l) {
  const imgs = l.images && l.images.length ? l.images : (l.image_url ? [l.image_url] : []);
  const img = imgs.length
    ? `<img src="${esc(imgs[0])}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.style.display='none'" />`
    : `<span>Нет фото</span>`;

  let catBadge = "";
  if (l.category === "clothing") {
    catBadge = `<span class="cat-badge cat-clothing">👕 Одежда</span>`;
  } else if (l.category === "footwear") {
    catBadge = `<span class="cat-badge cat-footwear">👟 Обувь</span>`;
  }

  const photoCnt = imgs.length > 1 ? `<span class="photo-count-pill">📷 ${imgs.length}</span>` : "";
  const deliv = l.has_delivery ? `<span class="deliv-pill">📦 Доставка</span>` : "";
  const brand = l.brand ? `<span class="brand-badge">${esc(l.brand)}</span>` : "";
  const size = l.size ? `<span class="size-badge">${esc(l.size)}</span>` : "";
  const drop = l.price_drop > 0
    ? `<span class="drop-badge" title="Старая цена: ${fmtPrice(l.prev_price)}">📉 −${l.price_drop_pct}%</span>`
    : "";
  const profit = l.est_profit != null && l.est_profit > 0
    ? `<span class="profit-badge" title="Ориентир чистой маржи после комиссии">💰 +${fmtPrice(l.est_profit)}</span>`
    : "";
  const nuances = (l.nuances || []).slice(0, 2)
    .map((n) => `<span class="nuance-badge">⚠️ ${esc(n)}</span>`)
    .join("");

  const status = l.status || "new";
  const locParts = [l.location, l.posted_at].filter(Boolean).join(" · ");
  const desc = l.description ? `<div class="desc-snippet">${esc(l.description)}</div>` : "";
  const reasons = (l.reasons || []).slice(0, 3).map((r) => `<li>${esc(r)}</li>`).join("");

  const titleEl = l.url
    ? `<a class="title-link" href="${esc(l.url)}" target="_blank" rel="noopener">${esc(l.title || "Объявление Avito")} ↗</a>`
    : `<div class="title-link">${esc(l.title || "(без названия)")}</div>`;

  return `
  <article class="card" data-id="${l.id}">
    <div class="thumb" data-inspect="${l.id}" title="Нажмите для осмотра всех фото и расчёта маржи">
      ${img}
      ${catBadge}
      <span class="score-badge" style="color:${scoreColor(l.score)}">${l.score}</span>
      ${deliv}
      ${photoCnt}
    </div>
    <div class="body">
      ${titleEl}
      <div class="meta-row">
        <span class="price">${fmtPrice(l.price)}</span>
        ${drop}
        ${profit}
      </div>
      <div class="meta-row">
        ${brand}
        ${size}
        ${nuances}
      </div>
      <div class="meta-row">
        <span class="status-pill status-${status}">${STATUS_LABEL[status] || status}</span>
        ${locParts ? `<span class="loc-line">${esc(locParts)}</span>` : ""}
      </div>
      ${desc}
      ${reasons ? `<ul class="reasons">${reasons}</ul>` : ""}
      <input class="note-input" type="text" placeholder="Заметка (бирка, замеры, торг…)" value="${esc(l.note)}" data-note="${l.id}" />
      <div class="card-actions">
        <button type="button" class="btn sm" data-inspect="${l.id}" title="Галерея фото и калькулятор маржи">🔍 Фото</button>
        <button type="button" class="btn sm green ${status === "authentic" ? "is-active" : ""}" data-act="authentic">✓ Ориг</button>
        <button type="button" class="btn sm amber ${status === "watch" ? "is-active" : ""}" data-act="watch">⭐ Торг</button>
        <button type="button" class="btn sm red ${status === "fake" ? "is-active" : ""}" data-act="fake">✕ Паль</button>
        <button type="button" class="btn sm ${status === "skipped" ? "is-active" : ""}" data-act="skipped">Скип</button>
      </div>
    </div>
  </article>`;
}

function bindCardActions(root) {
  root.querySelectorAll("[data-inspect]").forEach((el) => {
    el.addEventListener("click", () => openInspectModal(el.dataset.inspect));
  });

  root.querySelectorAll(".card").forEach((card) => {
    const id = card.dataset.id;
    card.querySelectorAll("[data-act]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await changeListingStatus(id, btn.dataset.act);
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

async function changeListingStatus(id, newStatus) {
  try {
    const updated = await api("PATCH", `/api/listings/${id}`, { status: newStatus });
    listingsById.set(String(id), updated);
    toast(`Статус: ${STATUS_LABEL[newStatus] || newStatus}`);
    refreshCounters();
    if (document.getElementById("tab-review").classList.contains("active")) loadReview();
    else if (document.getElementById("tab-deals").classList.contains("active")) loadDeals();
    else if (document.getElementById("tab-feed").classList.contains("active")) loadFeed();
  } catch (e) {
    toast(e.message, true);
  }
}

// ---------- Модалка детального осмотра и калькулятора маржи ----------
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

function renderInspectModal(l) {
  document.getElementById("ins-title").textContent = l.title || "Осмотр объявления";
  const imgs = inspectState.images;
  const curImg = imgs[inspectState.imgIdx] || "";

  const mainPhotoHtml = curImg
    ? `<img id="ins-main-img" src="${esc(curImg)}" alt="" referrerpolicy="no-referrer" />`
    : `<span class="muted">Фото отсутствует</span>`;

  const navBtns = imgs.length > 1
    ? `<button type="button" class="gal-nav prev" id="ins-prev">‹</button>
       <button type="button" class="gal-nav next" id="ins-next">›</button>`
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
        <button type="button" class="btn sm primary" id="ins-enrich-btn">🔎 Догрузить все фото и описание с Avito</button>
        <button type="button" class="btn sm" id="ins-find-dups">📷 Искать дубли по этому фото</button>
        ${l.url ? `<a class="btn sm" href="${esc(l.url)}" target="_blank" rel="noopener">Открыть на Avito ↗</a>` : ""}
      </div>
    </div>

    <div class="form-stack">
      <div class="meta-row">
        <span class="price" style="font-size:21px">${fmtPrice(l.price)}</span>
        ${l.brand ? `<span class="brand-badge">${esc(l.brand)}</span>` : ""}
        ${l.size ? `<span class="size-badge">Размер: ${esc(l.size)}</span>` : ""}
        ${l.has_delivery ? `<span class="tag">📦 Avito Доставка</span>` : ""}
      </div>

      ${l.location ? `<div class="muted">📍 ${esc(l.location)} ${l.posted_at ? "· " + esc(l.posted_at) : ""}</div>` : ""}

      ${sellerLine ? `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
          <span class="muted">👤 Продавец: <b>${esc(sellerLine)}</b></span>
          ${l.seller ? `<button type="button" class="btn sm danger-outline" id="ins-block-seller">🚫 В ЧС продавца</button>` : ""}
        </div>` : ""}

      ${(l.nuances || []).length ? `<div class="meta-row">${l.nuances.map((n) => `<span class="nuance-badge">⚠️ Нюанс: ${esc(n)}</span>`).join("")}</div>` : ""}

      <!-- Калькулятор чистой прибыли перекупа -->
      <div class="calc-card">
        <div style="font-weight:700;font-size:13px">💰 Калькулятор маржи перекупа (комиссия ${commissionPct}%)</div>
        <div class="form-grid-2">
          <div class="field">
            <label>Ожидаемая / факт. цена продажи, ₽</label>
            <input type="number" id="ins-target-input" min="0" step="500" value="${esc(targetVal)}" placeholder="Напр.: 14000" />
          </div>
          <div class="field" style="justify-content:flex-end">
            <button type="button" class="btn primary" id="ins-save-target">Сохранить цену продажи</button>
          </div>
        </div>
        <div id="ins-calc-output" class="calc-result"></div>
      </div>

      <div class="field">
        <label>Описание и параметры объявления</label>
        <div style="max-height:140px;overflow-y:auto;background:var(--panel-2);border:1px solid var(--line);border-radius:9px;padding:9px 11px;font-size:12.8px;white-space:pre-wrap">${esc(
          [l.params, l.description].filter(Boolean).join("\n\n") || "Описание короткое — нажмите «Догрузить все фото и описание с Avito»."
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

  updateCalcPreview(l.price, Number(targetVal) || 0);

  document.getElementById("ins-target-input").addEventListener("input", (e) => {
    updateCalcPreview(l.price, Number(e.target.value) || 0);
  });

  document.getElementById("ins-save-target").addEventListener("click", async () => {
    const val = document.getElementById("ins-target-input").value.trim();
    const tPrice = val === "" ? null : Number(val);
    try {
      const updated = await api("PATCH", `/api/listings/${l.id}`, { target_price: tPrice });
      listingsById.set(String(l.id), updated);
      toast("Расчёт цены перепродажи сохранён");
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
    btn.textContent = "⏳ Загружаем карточку Avito…";
    try {
      const enriched = await api("POST", `/api/listings/${l.id}/enrich`);
      listingsById.set(String(l.id), enriched);
      inspectState.images = enriched.images || [];
      inspectState.imgIdx = 0;
      renderInspectModal(enriched);
      toast(`Подгружено фото: ${inspectState.images.length}`);
      loadFeed();
    } catch (err) {
      toast(err.message, true);
      btn.disabled = false;
      btn.textContent = "🔎 Догрузить все фото и описание с Avito";
    }
  });

  document.getElementById("ins-find-dups").addEventListener("click", async () => {
    document.getElementById("inspect-modal").classList.add("hidden");
    switchTab("photo");
    document.getElementById("photo-result").innerHTML = `<span class="muted">Ищем дубли объявления #${l.id}…</span>`;
    try {
      const data = await api("POST", `/api/listings/${l.id}/similar-photos`);
      renderPhotoMatches(data);
    } catch (err) {
      toast(err.message, true);
    }
  });

  const blockBtn = document.getElementById("ins-block-seller");
  if (blockBtn && l.seller) {
    blockBtn.addEventListener("click", async () => {
      if (!confirm(`Добавить продавца «${l.seller}» в ЧС и удалить все его объявления?`)) return;
      try {
        const res = await api("POST", "/api/blacklist-seller", { seller: l.seller });
        toast(`Продавец скрыт, удалено лотов: ${res.removed_listings}`);
        document.getElementById("inspect-modal").classList.add("hidden");
        loadFeed();
        refreshCounters();
      } catch (err) {
        toast(err.message, true);
      }
    });
  }
}

function updateCalcPreview(buyPrice, sellPrice) {
  const el = document.getElementById("ins-calc-output");
  if (!el) return;
  if (!buyPrice || !sellPrice) {
    el.innerHTML = `<span class="muted">Введите ожидаемую цену перепродажи для расчёта чистой прибыли</span>`;
    return;
  }
  const net = Math.round(sellPrice * (1 - commissionPct / 100));
  const profit = net - buyPrice;
  const roi = Math.round((profit / buyPrice) * 100);
  const color = profit > 0 ? "var(--green)" : "var(--red)";
  const sign = profit > 0 ? "+" : "";
  el.innerHTML = `На руки: ${fmtPrice(net)} · Чистая прибыль: <span style="color:${color}">${sign}${fmtPrice(profit)} (${sign}${roi}% ROI)</span>`;
}

// ---------- Горячие клавиши ----------
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    document.querySelectorAll(".modal").forEach((m) => m.classList.add("hidden"));
    return;
  }

  // Листание фото в открытой модалке осмотра
  const insModal = document.getElementById("inspect-modal");
  if (!insModal.classList.contains("hidden") && !["INPUT", "TEXTAREA"].includes(document.activeElement?.tagName)) {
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

  // Быстрая проверка на вкладке «Проверка»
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

// ---------- Ручной скан Avito и живой прогресс ----------
document.querySelectorAll("[data-preset]").forEach((chip) => {
  chip.addEventListener("click", () => {
    const p = PRESETS[chip.dataset.preset];
    if (!p) return;
    document.getElementById("m-query").value = p.query;
    document.getElementById("m-type").value = p.type;
    document.getElementById("m-max").value = p.max;
    toast("Подставлена подборка — нажмите «Запустить ручной скан Avito»");
  });
});

function startProgressPolling() {
  const wrap = document.getElementById("scan-progress-wrap");
  const lbl = document.getElementById("scan-progress-label");
  const pctEl = document.getElementById("scan-progress-pct");
  const bar = document.getElementById("scan-progress-bar");
  wrap.classList.remove("hidden");
  lbl.textContent = "Подключение к Avito…";
  pctEl.textContent = "10%";
  bar.style.width = "10%";

  clearInterval(progressTimer);
  progressTimer = setInterval(async () => {
    try {
      const s = await api("GET", "/api/scan/status");
      if (s.running) {
        const p = s.progress_pct || 15;
        lbl.textContent = s.progress_label || "Сканируем…";
        pctEl.textContent = `${p}%`;
        bar.style.width = `${p}%`;
      }
    } catch (_) {}
  }, 900);
}

function stopProgressPolling() {
  clearInterval(progressTimer);
  progressTimer = null;
  document.getElementById("scan-progress-wrap").classList.add("hidden");
}

function renderScanReport(r) {
  const box = document.getElementById("scan-report");
  box.classList.remove("hidden", "blocked");
  if (r.blocked) box.classList.add("blocked");

  const engLabel = (r.engine || "").startsWith("browser")
    ? `Браузер (${r.engine.replace("browser:", "")})`
    : "Chrome TLS";

  const metrics = `
    <div class="report-metrics">
      <span class="metric-pill">С Avito: <b>${r.raw_found ?? 0}</b></span>
      <span class="metric-pill">Отсеяно мусора: <b>${r.junk_filtered ?? 0}</b></span>
      <span class="metric-pill">Годных: <b>${r.stored ?? 0}</b> (новых: <b>+${r.newly_added ?? r.stored ?? 0}</b>)</span>
      <span class="metric-pill">👕 Одежда: <b>${r.clothing_count ?? 0}</b></span>
      <span class="metric-pill">👟 Обувь: <b>${r.footwear_count ?? 0}</b></span>
      <span class="muted">Движок: ${esc(engLabel)}</span>
    </div>
  `;

  let warnHtml = "";
  if (r.warnings && r.warnings.length) {
    warnHtml = `<div class="muted" style="color:var(--yellow)">⚠️ ${esc(r.warnings.join(" "))}</div>`;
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
    only_delivery: document.getElementById("m-delivery").checked,
    expand_cyrillic: document.getElementById("m-cyrillic").checked,
  };

  btn.disabled = true;
  btn.textContent = "⏳ Идёт сканирование…";
  startProgressPolling();

  try {
    const r = await api("POST", "/api/scan/manual", payload);
    if (r.skipped) {
      toast(r.message || "Скан уже выполняется");
    } else {
      renderScanReport(r);
      toast(`Готово: годных ${r.stored} (👕 ${r.clothing_count}, 👟 ${r.footwear_count})`);
      await Promise.all([loadFeed(), loadFeedBrands(), refreshCounters()]);
    }
  } catch (err) {
    toast(err.message, true);
  } finally {
    stopProgressPolling();
    btn.disabled = false;
    btn.textContent = "🔍 Запустить ручной скан Avito";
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
    only_delivery: document.getElementById("m-delivery").checked,
    condition: "any",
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
      toast(`Фильтров проверено: ${r.filters_run}, годных: ${r.stored}`);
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
  toast("Открываем Edge/Chrome… Пройдите капчу на Avito (если появится), окно закроется само.");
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

// ---------- Лента ----------
document.querySelectorAll("#cat-tabs .seg-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#cat-tabs .seg-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    activeCategory = btn.dataset.cat || "";
    loadFeed();
  });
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

async function loadFeed() {
  const status = document.getElementById("filter-status").value;
  const brand = document.getElementById("filter-brand").value;
  const sort = document.getElementById("sort").value;
  const q = document.getElementById("search").value.trim();

  const params = new URLSearchParams({ sort });
  if (status) params.set("status", status);
  if (brand) params.set("brand", brand);
  if (activeCategory) params.set("category", activeCategory);
  if (onlyDeliveryFeed) params.set("only_delivery", "true");
  if (onlyDropFeed) params.set("only_price_drop", "true");
  if (q) params.set("q", q);

  const feed = document.getElementById("feed");
  try {
    const items = await api("GET", `/api/listings?${params.toString()}`);
    rememberListings(items);
    if (!items.length) {
      feed.innerHTML = `
        <div class="empty">
          По текущим условиям объявлений нет. Выберите быструю подборку выше или введите бренд и нажмите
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

document.getElementById("search").addEventListener("input", debounce(loadFeed, 260));
document.getElementById("filter-brand").addEventListener("change", loadFeed);
document.getElementById("filter-status").addEventListener("change", loadFeed);
document.getElementById("sort").addEventListener("change", loadFeed);

document.getElementById("export-csv").addEventListener("click", () => {
  window.location.href = "/api/export/listings.csv";
});

document.getElementById("clear-feed").addEventListener("click", async () => {
  const st = document.getElementById("filter-status").value;
  const label = st ? `все объявления со статусом «${STATUS_LABEL[st]}»` : "всю базу объявлений";
  if (!confirm(`Удалить ${label}?`)) return;
  try {
    const url = st ? `/api/listings?status=${encodeURIComponent(st)}` : "/api/listings";
    const r = await api("DELETE", url);
    toast(`Удалено объявлений: ${r.deleted}`);
    loadFeed();
    loadFeedBrands();
    refreshCounters();
  } catch (e) {
    toast(e.message, true);
  }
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
  if (f.only_delivery) tags.push(`<span class="tag">📦 Доставка</span>`);
  if (f.region) tags.push(`<span class="tag">регион: ${esc(f.region)}</span>`);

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
        toast(`«${r.filter}»: годных ${r.stored} (👕 ${r.clothing_count}, 👟 ${r.footwear_count})`);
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

// ---------- Поиск по фото (Drag&Drop + Ctrl+V из буфера обмена) ----------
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

const dropZone = document.getElementById("drop");
const photoFileInput = document.getElementById("photo-file");

function showPhotoPreviewFile(file) {
  const prev = document.getElementById("photo-preview");
  if (!file) {
    prev.classList.add("hidden");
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
  }
});

// Вставка скриншота по Ctrl+V
document.addEventListener("paste", (e) => {
  if (!document.getElementById("tab-photo").classList.contains("active")) return;
  const items = e.clipboardData?.items || [];
  for (const item of items) {
    if (item.type.startsWith("image/")) {
      const file = item.getAsFile();
      if (file) {
        const dt = new DataTransfer();
        dt.items.add(file);
        photoFileInput.files = dt.files;
        showPhotoPreviewFile(file);
        toast("Скриншот вставлен из буфера обмена — запускаем поиск!");
        runPhotoSearch();
      }
      break;
    }
  }
});

function renderPhotoMatches(data) {
  document.getElementById("photo-result").innerHTML =
    `<span class="ok">Проверено объявлений с фото: ${data.scanned} · Найдено совпадений: ${data.count}</span>`;
  const box = document.getElementById("photo-cards");
  if (!data.matches || !data.matches.length) {
    box.innerHTML = `<div class="empty">Похожих вещей среди собранных лотов не найдено. Увеличьте порог или просканируйте больше страниц.</div>`;
    return;
  }
  rememberListings(data.matches.map((m) => m.listing));
  box.innerHTML = data.matches.map((m) => {
    const badge = `<div class="meta-row"><span class="status-pill status-authentic">Сходство ${m.similarity}% · dist ${m.distance}</span></div>`;
    return cardHtml(m.listing).replace('<div class="body">', `<div class="body">${badge}`);
  }).join("");
  bindCardActions(box);
}

async function runPhotoSearch() {
  const btn = document.getElementById("photo-search-btn");
  const url = document.getElementById("photo-url").value.trim();
  const threshold = document.getElementById("photo-threshold").value;
  const fid = document.getElementById("photo-filter").value;

  if (!photoFileInput.files.length && !url) {
    toast("Выберите файл, вставьте скриншот (Ctrl+V) или укажите ссылку", true);
    return;
  }

  const fd = new FormData();
  if (photoFileInput.files.length) fd.append("file", photoFileInput.files[0]);
  if (url) fd.append("image_url", url);
  fd.append("threshold", threshold);
  if (fid) fd.append("filter_id", fid);

  btn.disabled = true;
  btn.textContent = "⏳ Сравниваем фото…";
  document.getElementById("photo-result").innerHTML = `<span class="muted">Параллельно сверяем фотографии объявлений…</span>`;

  try {
    const res = await fetch("/api/photo-search", { method: "POST", body: fd });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Ошибка поиска по фото");
    renderPhotoMatches(data);
  } catch (e) {
    toast(e.message, true);
    document.getElementById("photo-result").innerHTML = "";
  } finally {
    btn.disabled = false;
    btn.textContent = "🔍 Найти похожие объявления";
  }
}

document.getElementById("photo-search-btn").addEventListener("click", runPhotoSearch);

document.getElementById("recompute-btn").addEventListener("click", async () => {
  const btn = document.getElementById("recompute-btn");
  btn.disabled = true;
  btn.textContent = "⏳ Считаем хеши…";
  try {
    const r = await api("POST", "/api/recompute-hashes");
    toast(`Хешей рассчитано: ${r.done}, осталось без хеша: ${r.remaining}`);
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "🔄 Досчитать хеши фото в базе";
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
      box.innerHTML = `<div class="muted" style="padding:18px 4px">Журнал пока пуст — запустите первый скан Avito.</div>`;
      return;
    }
    const rows = logs.map((lg) => `
      <tr>
        <td class="muted">${esc(lg.created_at)}</td>
        <td><b>${esc(lg.query_label)}</b></td>
        <td>${esc(lg.engine)}</td>
        <td>${lg.raw_found}</td>
        <td>${lg.junk_filtered}</td>
        <td><b>${lg.stored}</b> (👕 ${lg.clothing_count} / 👟 ${lg.footwear_count})</td>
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
            <th>С Avito</th>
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
    document.getElementById("set-blocked-sellers").value = (s.blocked_sellers || []).join("\n");
  } catch (e) {
    toast(e.message, true);
  }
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
    blocked_sellers: document.getElementById("set-blocked-sellers").value.split("\n").map((x) => x.trim()).filter(Boolean),
  };
  try {
    const saved = await api("POST", "/api/settings", payload);
    commissionPct = Number(saved.commission_pct ?? 7.0);
    document.getElementById("m-cyrillic").checked = !!saved.expand_cyrillic_brands;
    toast("Настройки сохранены");
    loadFeed();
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

    const profitColor = (s.realized_profit || 0) >= 0 ? "var(--green)" : "var(--red)";

    box.innerHTML = `
      <div class="stat-card"><div class="num">${s.total}</div><div class="lbl">Всего лотов в базе</div></div>
      <div class="stat-card"><div class="num" style="color:#60a5fa">👕 ${s.clothing ?? 0}</div><div class="lbl">Одежда</div></div>
      <div class="stat-card"><div class="num" style="color:var(--teal)">👟 ${s.footwear ?? 0}</div><div class="lbl">Обувь</div></div>
      <div class="stat-card"><div class="num">${s.price_drops ?? 0}</div><div class="lbl">Лотов со скидкой 📉</div></div>
      <div class="stat-card"><div class="num">${fmtPrice(s.bought_sum)}</div><div class="lbl">Вложено в закуп</div></div>
      <div class="stat-card"><div class="num" style="color:${profitColor}">${fmtPrice(s.realized_profit)}</div><div class="lbl">Чистая прибыль (продано)</div></div>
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
initBrandsAutocomplete();
loadSettings();
loadFeed();
loadFeedBrands();
refreshCounters();
setInterval(refreshCounters, 20000);
