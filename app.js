const SOURCE_NAMES = {
  github: "GitHub",
  hackernews: "Hacker News",
  stackoverflow: "Stack Overflow"
};
const FAVORITES_KEY = "srez.favorites";
const grid = document.querySelector("#trend-grid");
const emptyState = document.querySelector("#empty-state");
const detailDialog = document.querySelector("#detail-dialog");
const addDialog = document.querySelector("#add-dialog");
const detailContent = document.querySelector("#detail-content");

let trends = [];
let sourceStatus = {};
let selectedCategory = "Все";
let favoritesOnly = false;
let searchQuery = "";
let sortMode = "score";
let refreshPhase = "idle";

function readFavorites() {
  try {
    const stored = JSON.parse(localStorage.getItem(FAVORITES_KEY) || "[]");
    return new Set(Array.isArray(stored) ? stored.filter((id) => typeof id === "string") : []);
  } catch (error) {
    console.warn("Не удалось прочитать список избранного.", error);
    return new Set();
  }
}

const favorites = readFavorites();

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[character]);
}

async function requestJson(path, options = {}) {
  const response = await fetch(path, {
    cache: "no-store",
    headers: { "Content-Type": "application/json", ...options.headers },
    ...options
  });
  let payload;
  try {
    payload = await response.json();
  } catch {
    throw new Error(`Сервер вернул ответ без JSON (HTTP ${response.status}).`);
  }
  if (!response.ok) {
    const detail = typeof payload.detail === "string" ? payload.detail : `HTTP ${response.status}`;
    throw new Error(detail);
  }
  return payload;
}

function formatDate(value) {
  if (!value) return "ещё не обновлялось";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "дата неизвестна";
  return new Intl.DateTimeFormat("ru-RU", {
    day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"
  }).format(date);
}

function formatChange(value) {
  const rounded = Math.round(Number(value) || 0);
  return `${rounded > 0 ? "+" : ""}${rounded}%`;
}

function activeSources(trend) {
  return Object.entries(trend.sources || {})
    .filter(([, values]) => values.recent > 0 || values.previous > 0)
    .map(([id]) => ({ id, name: SOURCE_NAMES[id] || id }));
}

function sparkline(history) {
  const values = history.map((point) => Number(point.value) || 0);
  if (!values.length) values.push(0);
  if (values.length === 1) values.unshift(values[0]);
  const width = 240;
  const height = 42;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const points = values.map((value, index) => {
    const x = (index / (values.length - 1)) * width;
    const y = height - ((value - min) / (max - min || 1)) * (height - 8) - 4;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const area = `0,${height} ${points.join(" ")} ${width},${height}`;
  const last = points[points.length - 1].split(",");
  return `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Измеренные сигналы по обновлениям">
    <polygon class="chart-fill" fill="#587a50" points="${area}"></polygon>
    <polyline class="chart-line" points="${points.join(" ")}"></polyline>
    <circle class="chart-end" cx="${last[0]}" cy="${last[1]}" r="2.8"></circle>
  </svg>`;
}

function saveFavorites() {
  try {
    localStorage.setItem(FAVORITES_KEY, JSON.stringify([...favorites]));
  } catch (error) {
    console.error("Не удалось сохранить избранное.", error);
    document.querySelector("#api-status").textContent = "Браузер не разрешил сохранить избранное.";
  }
}

function updateFavoritesToggle() {
  const toggle = document.querySelector("#favorites-toggle");
  const label = favoritesOnly ? "Показать все темы" : "Показать избранное";
  toggle.setAttribute("aria-pressed", String(favoritesOnly));
  toggle.setAttribute("aria-label", label);
  toggle.title = label;
  toggle.firstChild.textContent = favoritesOnly ? "★ " : "☆ ";
}

function selectCategory(category) {
  selectedCategory = category;
  document.querySelectorAll(".filter-tab").forEach((tab) => {
    const selected = tab.dataset.category === category;
    tab.classList.toggle("selected", selected);
    tab.setAttribute("aria-pressed", String(selected));
  });
}

function render() {
  let visible = trends.filter((trend) => {
    const matchesCategory = selectedCategory === "Все" || trend.category === selectedCategory;
    const searchableSources = activeSources(trend)
      .map(({ id, name }) => `${id} ${name}`).join(" ");
    const searchable = `${trend.id} ${trend.name} ${trend.category} ${trend.description} ${searchableSources}`.toLowerCase();
    return matchesCategory && searchable.includes(searchQuery.toLowerCase())
      && (!favoritesOnly || favorites.has(trend.id));
  });

  if (sortMode === "score") visible.sort((a, b) => b.score - a.score);
  if (sortMode === "momentum") visible.sort((a, b) => b.change_percent - a.change_percent);
  if (sortMode === "name") visible.sort((a, b) => a.name.localeCompare(b.name, "ru"));
  if (sortMode === "volume") visible.sort((a, b) => b.recent_total - a.recent_total);

  document.querySelector("#tracked-count").textContent = trends.length;
  document.querySelector("#rising-count").textContent = trends.filter((trend) => trend.change_percent > 0).length;
  document.querySelector("#source-count").textContent = Object.keys(SOURCE_NAMES).length;
  document.querySelector("#results-label").textContent = favoritesOnly
    ? "ИЗБРАННОЕ"
    : selectedCategory === "Все" ? "НАБЛЮДАЕМЫЕ ТЕМЫ" : selectedCategory.toUpperCase();
  document.querySelector("#results-count").textContent = `Показано ${visible.length} из ${trends.length}`;

  grid.innerHTML = visible.map((trend) => {
    const isFavorite = favorites.has(trend.id);
    const favoriteLabel = isFavorite
      ? `Убрать ${trend.name} из избранного`
      : `Добавить ${trend.name} в избранное`;
    const change = Number(trend.change_percent) || 0;
    const sourceList = activeSources(trend).map(({ name }) => name).join(" · ");
    const history = trend.history || [];
    return `<article class="trend-card" data-id="${escapeHtml(trend.id)}" data-category="${escapeHtml(trend.category)}" tabindex="0" aria-label="${escapeHtml(trend.name)} — открыть измерения">
      <div class="card-top">
        <span class="category-tag">${escapeHtml(trend.category)}</span>
        ${trend.id.startsWith("discovered-") ? '<span class="discovered-tag">НАЙДЕНО ПО МЕТКАМ</span>' : ""}
        <div class="card-actions">
          <span class="trend-date">оценка ${Number(trend.score) || 0} / 100</span>
          <button class="star-button${isFavorite ? " is-favorite" : ""}" data-favorite="${escapeHtml(trend.id)}" aria-label="${escapeHtml(favoriteLabel)}" title="${escapeHtml(favoriteLabel)}" aria-pressed="${isFavorite}">${isFavorite ? "★" : "☆"}</button>
        </div>
      </div>
      <h2>${escapeHtml(trend.name)}</h2>
      <p class="trend-summary">${escapeHtml(trend.description)}</p>
      <div class="chart-area">${sparkline(history)}<div class="chart-label"><span>${history.length > 1 ? formatDate(history[0].at) : "первое измерение"}</span><span>${history.length ? formatDate(history[history.length - 1].at) : "нет данных"}</span></div></div>
      <div class="card-bottom"><span class="momentum${change < 0 ? " down" : ""}">${formatChange(change)} <span aria-hidden="true">${change < 0 ? "↘" : "↗"}</span></span><span class="card-source">${escapeHtml(sourceList || `${trend.recent_total} сигналов`)}</span></div>
    </article>`;
  }).join("");

  emptyState.hidden = visible.length > 0;
  grid.hidden = visible.length === 0;
  const emptyTitle = emptyState.querySelector("strong");
  const emptyCopy = emptyState.querySelector("p");
  const resetFilters = emptyState.querySelector("#reset-filters");
  resetFilters.hidden = !favoritesOnly && selectedCategory === "Все" && !searchQuery;
  if (!trends.length) {
    emptyTitle.textContent = refreshPhase === "running" ? "Собираем первые данные" : "Пока нет собранных данных";
    emptyCopy.textContent = refreshPhase === "running"
      ? "Темы появятся здесь после завершения сбора."
      : "Запросите обновление, чтобы собрать первые сигналы.";
  } else if (favoritesOnly) {
    emptyTitle.textContent = "В избранном пока нет тем";
    emptyCopy.textContent = "Добавьте тему в избранное, нажав на звёздочку в её карточке.";
  } else if (searchQuery) {
    emptyTitle.textContent = "По запросу ничего не нашлось";
    emptyCopy.textContent = "Проверьте написание или попробуйте другой запрос.";
  } else if (selectedCategory !== "Все") {
    emptyTitle.textContent = "В этой категории пока нет тем";
    emptyCopy.textContent = "Выберите другую категорию или посмотрите все темы.";
  } else {
    emptyTitle.textContent = "Ничего не нашлось";
    emptyCopy.textContent = "Попробуйте изменить запрос или фильтр.";
  }

  grid.querySelectorAll(".trend-card").forEach((card) => {
    card.addEventListener("click", (event) => {
      if (!event.target.closest("[data-favorite]")) showDetails(card.dataset.id);
    });
    card.addEventListener("keydown", (event) => {
      if ((event.key === "Enter" || event.key === " ") && event.target === card) {
        event.preventDefault();
        showDetails(card.dataset.id);
      }
    });
  });
  grid.querySelectorAll("[data-favorite]").forEach((button) => {
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      const id = button.dataset.favorite;
      if (favorites.has(id)) favorites.delete(id);
      else favorites.add(id);
      saveFavorites();
      render();
    });
  });
}

function renderSources(statuses = {}, notice = "") {
  const label = document.querySelector("#api-status");
  if (!Object.keys(statuses).length) {
    label.textContent = notice || (refreshPhase === "running"
      ? "Собираем первые измерения из открытых источников…"
      : "Источники подключатся при запуске сервера.");
    return;
  }
  const stateLabels = { ok: "работает", partial: "частично", error: "ошибка" };
  const states = Object.entries(SOURCE_NAMES).map(([id, name]) => {
    const state = statuses[id]?.status || "нет данных";
    return `<span class="source-pill ${escapeHtml(state)}"><i></i>${name}<strong>${escapeHtml(stateLabels[state] || state)}</strong></span>`;
  }).join("");
  const failures = Object.entries(statuses)
    .filter(([, source]) => source.status !== "ok")
    .map(([id, source]) => {
      const errors = Object.entries(source.errors || {});
      const message = errors.length
        ? errors.slice(0, 2).map(([query, error]) => `${query}: ${error}`).join("\n")
          + (errors.length > 2 ? `\nЕщё ошибок: ${errors.length - 2}` : "")
        : source.message || "";
      return message
        ? `<li><strong>${escapeHtml(SOURCE_NAMES[id] || id)}</strong><pre>${escapeHtml(message)}</pre></li>`
        : "";
    })
    .filter(Boolean)
    .join("");
  label.innerHTML = `${notice ? `<span class="source-warning">${escapeHtml(notice)}</span>` : ""}<div class="source-status-row"><strong>Источники</strong><span class="source-list">${states}</span></div>${failures ? `<details class="source-errors"><summary>Подробности ошибок</summary><ul>${failures}</ul></details>` : ""}`;
}

async function loadDashboard() {
  try {
    const dashboard = await requestJson("/api/trends?sort=score");
    trends = dashboard.trends || [];
    sourceStatus = dashboard.sources || {};
    const lastAttempt = dashboard.last_attempt;
    if (lastAttempt?.sources && lastAttempt.status !== "ok") {
      sourceStatus = lastAttempt.sources;
    }
    if (dashboard.updated_at) {
      document.querySelector("#updated-at").textContent = `обновлено ${formatDate(dashboard.updated_at)}`;
      document.querySelector("#connection-label").innerHTML = `<span class="live-dot"></span> измерения сохранены`;
    }
    const notice = lastAttempt?.status === "failed"
      ? "Последний сбор не удался. Проверьте причины ошибки ниже."
      : lastAttempt?.status === "partial" ? "Некоторые источники ответили с ошибкой." : "";
    renderSources(sourceStatus, notice);
    render();
  } catch (error) {
    console.error("Не удалось загрузить тренды.", error);
    document.querySelector("#connection-label").innerHTML = '<span class="error-dot"></span> сервер недоступен';
    document.querySelector("#api-status").textContent = `Не удалось получить данные: ${error.message}. Запустите backend по инструкции в README.`;
    emptyState.hidden = false;
    grid.hidden = true;
    emptyState.querySelector("strong").textContent = "Нет соединения с сервером";
    emptyState.querySelector("p").textContent = "Откройте страницу через FastAPI, а не напрямую как файл.";
    emptyState.querySelector("#reset-filters").hidden = true;
  }
}

async function refreshStatus() {
  try {
    const data = await requestJson("/api/status");
    refreshPhase = data.refresh?.phase || "idle";
    const refreshButton = document.querySelector("#refresh-button");
    refreshButton.disabled = refreshPhase === "running";
    refreshButton.innerHTML = refreshPhase === "running"
      ? '<span class="spinner" aria-hidden="true"></span> Сбор…'
      : '↻ <span>Обновить</span>';
    if (refreshPhase === "running") {
      document.querySelector("#api-status").textContent = "Получаем свежие данные из GitHub, Hacker News и Stack Overflow…";
    } else if (data.last_attempt?.status === "failed") {
      sourceStatus = data.last_attempt.sources || sourceStatus;
      renderSources(sourceStatus, data.updated_at
        ? `Последний сбор не удался. Показываем данные от ${formatDate(data.updated_at)}.`
        : "Последний сбор не удался. Проверьте причины ошибки ниже.");
    } else if (data.last_attempt?.status === "partial") {
      sourceStatus = data.last_attempt.sources || sourceStatus;
      renderSources(sourceStatus, "Некоторые источники ответили с ошибкой.");
    } else if (data.refresh?.error && data.updated_at) {
      renderSources(sourceStatus, `Часть запросов завершилась с ошибкой: ${data.refresh.error}`);
    } else if (data.refresh?.error && !data.updated_at) {
      document.querySelector("#api-status").textContent = `Последний сбор не завершился: ${data.refresh.error}`;
    } else if (!data.updated_at && Object.keys(sourceStatus).length === 0) {
      renderSources(sourceStatus);
    }
    if (data.updated_at && !document.querySelector("#updated-at").textContent.includes("обновлено")) {
      document.querySelector("#updated-at").textContent = `обновлено ${formatDate(data.updated_at)}`;
    }
    if (data.updated_at && sourceStatus && Object.keys(sourceStatus).length === 0) {
      await loadDashboard();
    }
    render();
  } catch (error) {
    refreshPhase = "error";
    document.querySelector("#refresh-button").disabled = false;
    document.querySelector("#api-status").textContent = `Не удалось проверить состояние сервера: ${error.message}`;
  }
}

async function showDetails(id) {
  const current = trends.find((item) => item.id === id);
  if (!current) return;
  detailContent.innerHTML = `<p class="detail-copy">Загружаем измерения…</p>`;
  detailDialog.showModal();
  let trend = current;
  let detailError = "";
  try {
    trend = await requestJson(`/api/trends/${encodeURIComponent(id)}`);
  } catch (error) {
    console.error("Не удалось загрузить подробности темы.", error);
    detailError = error.message;
  }
  const names = { github: "GitHub", hackernews: "Hacker News", stackoverflow: "Stack Overflow" };
  const sources = Object.entries(names).map(([id, label]) => {
    const counts = trend.sources?.[id] || { recent: 0, previous: 0 };
    const url = trend.source_links?.[id];
    const sourceLink = url
      ? `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">источник ↗</a>`
      : "";
    return `<div class="detail-source-row"><span>${label}</span><strong>${counts.recent} <small>сейчас</small> / ${counts.previous} <small>раньше</small></strong>${sourceLink}</div>`;
  }).join("");
  detailContent.innerHTML = `${detailError ? `<p class="detail-error" role="status">Не удалось обновить подробности: ${escapeHtml(detailError)}. Показаны сведения из карточки.</p>` : ""}
    <span class="category-tag">${escapeHtml(trend.category)}</span>
    <h2 id="detail-title">${escapeHtml(trend.name)}<span class="period">.</span></h2>
    <p class="detail-copy">${escapeHtml(trend.description)}</p>
    <div class="detail-stats">
      <div class="detail-stat"><small>Оценка</small><strong>${Number(trend.score) || 0}<span class="detail-unit"> / 100</span></strong></div>
      <div class="detail-stat"><small>Изменение сигнала</small><strong>${formatChange(trend.change_percent)}</strong></div>
      <div class="detail-stat"><small>Сигналы за 7 дней</small><strong>${Number(trend.recent_total) || 0}</strong></div>
    </div>
    <div class="detail-sources">${sources}</div>
    <p class="detail-source">Сравнение с предыдущими семью днями. Подробности и ограничения выборки — в разделе «О проекте».</p>`;
}

async function queueRefresh() {
  const button = document.querySelector("#refresh-button");
  button.disabled = true;
  try {
    await requestJson("/api/refresh", { method: "POST" });
    refreshPhase = "running";
    await refreshStatus();
  } catch (error) {
    button.disabled = false;
    document.querySelector("#api-status").textContent = `Не удалось запустить обновление: ${error.message}`;
  }
}

document.querySelector("#category-tabs").addEventListener("click", (event) => {
  const button = event.target.closest("[data-category]");
  if (!button) return;
  selectCategory(button.dataset.category);
  render();
});
document.querySelector("#search").addEventListener("input", (event) => {
  searchQuery = event.target.value.trim();
  render();
});
document.querySelector("#sort").addEventListener("change", (event) => {
  sortMode = event.target.value;
  render();
});
document.querySelector("#favorites-toggle").addEventListener("click", () => {
  favoritesOnly = !favoritesOnly;
  updateFavoritesToggle();
  render();
});
document.querySelector("#reset-filters").addEventListener("click", () => {
  selectCategory("Все");
  favoritesOnly = false;
  searchQuery = "";
  document.querySelector("#search").value = "";
  updateFavoritesToggle();
  render();
});
document.querySelector("#refresh-button").addEventListener("click", queueRefresh);
document.querySelector("#open-add").addEventListener("click", () => addDialog.showModal());
document.querySelectorAll("[data-close]").forEach((button) => {
  button.addEventListener("click", () => button.closest("dialog").close());
});
[detailDialog, addDialog].forEach((dialog) => {
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
});
document.querySelector("#add-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const formElement = event.currentTarget;
  const formData = new FormData(formElement);
  const name = String(formData.get("name") || "").trim();
  const message = document.querySelector("#form-message");
  if (!name) {
    message.textContent = "Введите название темы.";
    document.querySelector("#topic-name").focus();
    return;
  }
  const keywords = String(formData.get("keywords") || "")
    .split(/[,\n]/).map((value) => value.trim()).filter(Boolean).slice(0, 8);
  const submit = formElement.querySelector(".submit-button");
  submit.disabled = true;
  message.textContent = "Добавляем тему…";
  try {
    const result = await requestJson("/api/topics", {
      method: "POST",
      body: JSON.stringify({
        name,
        category: String(formData.get("category")),
        description: String(formData.get("description") || "").trim(),
        keywords,
        stackoverflow_tag: String(formData.get("stackoverflow_tag") || "").trim() || null
      })
    });
    message.textContent = result.message;
    formElement.reset();
    selectCategory("Все");
    await loadDashboard();
    window.setTimeout(() => addDialog.close(), 1100);
  } catch (error) {
    message.textContent = error.message;
  } finally {
    submit.disabled = false;
  }
});
document.addEventListener("keydown", (event) => {
  if (event.key === "/" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) {
    event.preventDefault();
    document.querySelector("#search").focus();
  }
});

render();
loadDashboard();
refreshStatus();
window.setInterval(async () => {
  await refreshStatus();
  if (refreshPhase !== "running") await loadDashboard();
}, 15000);
