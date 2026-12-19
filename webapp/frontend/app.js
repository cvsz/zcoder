const byId = (id) => document.getElementById(id);
const state = {
  sessionId: null,
  busy: false,
  apiBase: "",
  apiKey: "",
  online: false,
  adminRefreshTimer: null,
  sectors: [],
  sectorStatus: {},
};

const ids = [
  "transcript", "chatForm", "promptInput", "sendBtn", "modelSelect",
  "personalitySelect", "agentSelect", "skillSelect", "tempRange", "tempVal", "maxTokensInput",
  "systemPrompt", "newSessionBtn", "sessionIdTag", "healthText", "streamToggle",
  "sessionList", "sessionCount", "connectionPill", "connectionLabel",
  "connectionDialog", "apiBaseInput", "apiKeyInput", "openConnectionBtn",
  "heroConnectBtn", "connectionForm", "clearApiBtn", "closeConnectionBtn",
  "saveApiBtn", "themeToggle", "modelMetric", "agentMetric", "skillMetric",
  "versionMetric", "sectorList", "refreshSectorsBtn", "saveConfigBtn",
  "downloadUrl", "downloadFilename", "downloadModelBtn", "downloadStatus",
  "refreshAdminBtn", "adminReport", "queueTaskBtn", "taskQueue",
  "reportUpdatedAt", "refreshReportsBtn",
  "metricTasks", "metricSessions", "metricModels", "metricUptime", "metricAgents", "metricSkills",
  "reportSystem", "reportHardware", "reportProviders", "reportModels", "reportSessions", "reportConfig",
];
const ui = Object.fromEntries(ids.map((id) => [id, byId(id)]));

function normalizeApiBase(value) {
  const raw = (value || "").trim();
  if (!raw) return "";
  const url = new URL(raw);
  const local = ["localhost", "127.0.0.1", "::1"].includes(url.hostname);
  if (url.protocol !== "https:" && !(local && url.protocol === "http:")) {
    throw new Error("Use HTTPS for remote APIs (HTTP is allowed only on localhost).");
  }
  if (url.username || url.password || url.search || url.hash) {
    throw new Error("API URL must not include credentials, query parameters, or fragments.");
  }
  return url.toString().replace(/\/$/, "");
}

function loadApiBase() {
  const query = new URLSearchParams(location.search).get("api");
  if (query) {
    try {
      const value = normalizeApiBase(query);
      localStorage.setItem("zcoder-api-base", value);
      return value;
    } catch {
      // Ignore malformed URL parameters and use the saved origin.
    }
  }
  try {
    return normalizeApiBase(localStorage.getItem("zcoder-api-base") || "");
  } catch {
    return "";
  }
}

state.apiBase = loadApiBase();

function apiUrl(path) {
  const suffix = path.startsWith("/") ? path : `/${path}`;
  const apiPath = suffix.startsWith("/api/") ? suffix : `/api${suffix}`;
  return `${state.apiBase}${apiPath}`;
}

function apiHeaders(extra = {}) {
  const headers = { "Content-Type": "application/json", ...extra };
  if (state.apiKey) headers.Authorization = `Bearer ${state.apiKey}`;
  return headers;
}

async function decodeResponse(response, path) {
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = data.detail || data.error?.message || `${path} → HTTP ${response.status}`;
    const error = new Error(detail);
    error.status = response.status;
    throw error;
  }
  return data;
}

async function request(path, options = {}) {
  const response = await fetch(apiUrl(path), {
    ...options,
    headers: apiHeaders(options.headers || {}),
  });
  return decodeResponse(response, path);
}

const getJSON = (path) => request(path);
const postJSON = (path, body) => request(path, { method: "POST", body: JSON.stringify(body) });

function applyTheme(theme) {
  const selected = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = selected;
  document.documentElement.dataset.bsTheme = selected;
  localStorage.setItem("zcoder-theme", selected);
  ui.themeToggle.checked = selected === "dark";
}

function setConnection(online, message) {
  if (!online && state.adminRefreshTimer !== null) {
    window.clearInterval(state.adminRefreshTimer);
    state.adminRefreshTimer = null;
  }
  state.online = online;
  ui.connectionPill.classList.toggle("online", online);
  ui.connectionLabel.textContent = message;
  ui.healthText.textContent = online ? "backend healthy" : "backend unavailable";
}

function openConnection() {
  ui.apiBaseInput.value = state.apiBase;
  ui.apiKeyInput.value = state.apiKey;
  ui.connectionDialog.showModal();
}

ui.openConnectionBtn.addEventListener("click", openConnection);
ui.heroConnectBtn.addEventListener("click", openConnection);
ui.closeConnectionBtn.addEventListener("click", () => ui.connectionDialog.close());
ui.connectionDialog.addEventListener("click", (event) => {
  if (event.target === ui.connectionDialog) ui.connectionDialog.close();
});
ui.clearApiBtn.addEventListener("click", async () => {
  state.apiBase = "";
  ui.apiBaseInput.value = "";
  localStorage.removeItem("zcoder-api-base");
  ui.connectionDialog.close();
  await bootstrap();
});
ui.connectionForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    state.apiBase = normalizeApiBase(ui.apiBaseInput.value);
    state.apiKey = ui.apiKeyInput.value.trim();
    if (state.apiBase) localStorage.setItem("zcoder-api-base", state.apiBase);
    else localStorage.removeItem("zcoder-api-base");
    ui.connectionDialog.close();
    await bootstrap();
  } catch (error) {
    showError(error.message);
  }
});

function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]);
}

function renderLite(target, text) {
  target.replaceChildren();
  const parts = String(text).split(/```([\w+-]*)\n?([\s\S]*?)```/g);
  for (let index = 0; index < parts.length; index += 3) {
    if (parts[index]) {
      const span = document.createElement("span");
      span.innerHTML = escapeHtml(parts[index])
        .replace(/`([^`]+)`/g, "<code>$1</code>")
        .replace(/\n/g, "<br>");
      target.appendChild(span);
    }
    if (parts[index + 2] !== undefined) {
      const pre = document.createElement("pre");
      const code = document.createElement("code");
      const button = document.createElement("button");
      code.textContent = parts[index + 2].replace(/\n$/, "");
      button.className = "copy-btn";
      button.textContent = "copy";
      button.type = "button";
      button.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(parts[index + 2]);
          button.textContent = "copied";
          setTimeout(() => { button.textContent = "copy"; }, 1200);
        } catch {
          button.textContent = "copy unavailable";
        }
      });
      pre.append(code, button);
      target.appendChild(pre);
    }
  }
}

function addMessage(role, text, meta = "") {
  const row = document.createElement("div");
  const symbol = document.createElement("div");
  const content = document.createElement("div");
  const bubble = document.createElement("div");
  row.className = `msg ${role}`;
  symbol.className = "symbol";
  symbol.textContent = role === "user" ? "$" : role === "error" ? "!" : ">";
  bubble.className = "bubble";
  if (role === "assistant") renderLite(bubble, text);
  else bubble.textContent = text;
  content.appendChild(bubble);
  if (meta) {
    const metadata = document.createElement("div");
    metadata.className = "meta";
    metadata.textContent = meta;
    content.appendChild(metadata);
  }
  row.append(symbol, content);
  ui.transcript.appendChild(row);
  ui.transcript.scrollTop = ui.transcript.scrollHeight;
  return bubble;
}

function showError(message) {
  addMessage("error", message || "The request failed.");
}

function setBusy(busy) {
  state.busy = busy;
  ui.sendBtn.disabled = busy;
  ui.sendBtn.textContent = busy ? "Running…" : "Run task →";
}

function fillSelect(select, items, valueKey = "name", label = (item) => item.name) {
  const selected = select.value;
  const emptyOption = select.querySelector('option[value=""]');
  select.replaceChildren();
  if (emptyOption) select.appendChild(emptyOption);
  for (const item of items) {
    const option = document.createElement("option");
    option.value = item[valueKey];
    option.textContent = label(item);
    select.appendChild(option);
  }
  if ([...select.options].some((option) => option.value === selected)) select.value = selected;
}

function renderSectors() {
  ui.sectorList.replaceChildren();
  if (!state.sectors.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = "No model servers are configured.";
    ui.sectorList.appendChild(empty);
    return;
  }
  for (const sector of state.sectors) {
    const item = document.createElement("div");
    item.className = "sector-item";
    const details = document.createElement("div");
    const name = document.createElement("strong");
    const status = document.createElement("small");
    name.textContent = sector.name;
    status.textContent = `${sector.status} · ${sector.host}:${sector.port}`;
    details.append(name, status);
    const controls = document.createElement("div");
    controls.className = "sector-actions";
    for (const action of ["start", "stop", "restart", "health"]) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn btn-outline-secondary btn-sm";
      button.textContent = action;
      button.setAttribute("aria-label", `${action} model server ${sector.name}`);
      button.addEventListener("click", () => controlSector(sector.name, action, button));
      controls.appendChild(button);
    }
    item.append(details, controls);
    ui.sectorList.appendChild(item);
  }
}

async function refreshSectors() {
  state.sectors = await getJSON("/model-sectors");
  for (const sector of state.sectors) {
    state.sectorStatus[sector.name] = sector.status.toLowerCase().includes("running") ? "running" : "stopped";
  }
  renderSectors();
  const models = [...ui.modelSelect.options];
  for (const option of models) {
    if (state.sectorStatus[option.value]) {
      const model = state.sectors.find((sector) => sector.name === option.value);
      option.textContent = `${model.alias || model.name} · ${state.sectorStatus[option.value]}`;
    }
  }
}

async function controlSector(name, action, button) {
  button.disabled = true;
  try {
    const result = await postJSON(`/model-sectors/${encodeURIComponent(name)}/control`, { action });
    if (action === "health") {
      const status = state.sectors.find((sector) => sector.name === name);
      if (status) status.status = result.healthy ? "running · healthy" : "unhealthy";
      renderSectors();
      return;
    }
    await refreshSectors();
  } catch (error) {
    showError(error.message);
  } finally {
    button.disabled = false;
  }
}

async function loadCapabilities() {
  const version = await getJSON("/version");
  ui.versionMetric.textContent = `v${version.version}`;
  const results = await Promise.allSettled([
    getJSON("/models"), getJSON("/agents"), getJSON("/skills"), getJSON("/personalities"),
  ]);
  const [models, agents, skills, personalities] = results;
  if (models.status === "fulfilled") {
    fillSelect(ui.modelSelect, models.value, "id", (model) => `${model.display_name}${model.tier ? ` · ${model.tier}` : ""}`);
    ui.modelMetric.textContent = models.value.length;
  } else if (models.reason.status === 401) {
    ui.connectionLabel.textContent = "API connected · enter a valid bearer key to load protected model and control features";
  } else {
    throw models.reason;
  }
  if (agents.status === "fulfilled") {
    fillSelect(ui.agentSelect, agents.value);
    ui.agentMetric.textContent = agents.value.length;
  }
  if (skills.status === "fulfilled") {
    fillSelect(ui.skillSelect, skills.value);
    ui.skillMetric.textContent = skills.value.length;
  }
  if (personalities.status === "fulfilled") fillSelect(ui.personalitySelect, personalities.value);
  try {
    const config = await getJSON("/config");
    if (config.model && [...ui.modelSelect.options].some((option) => option.value === config.model)) {
      ui.modelSelect.value = config.model;
    }
    if (Number.isFinite(config.temperature)) {
      ui.tempRange.value = config.temperature;
      ui.tempVal.textContent = Number(config.temperature).toFixed(2);
    }
    if (Number.isInteger(config.max_tokens) && config.max_tokens >= 1 && config.max_tokens <= 64000) {
      ui.maxTokensInput.value = config.max_tokens;
    }
  } catch (error) {
    if (error.status !== 401) throw error;
  }
  if (!ui.modelSelect.value) {
    const availableModel = [...ui.modelSelect.options].find((option) => option.value);
    if (availableModel) ui.modelSelect.value = availableModel.value;
  }
  try {
    await refreshSectors();
  } catch (error) {
    ui.sectorList.textContent = `Unable to load model servers: ${error.message}`;
  }
}

function renderReportSection(title, data) {
  const section = document.createElement("section");
  section.className = "admin-report-section";
  const heading = document.createElement("h4");
  heading.textContent = title;
  section.appendChild(heading);
  const table = document.createElement("table");
  table.className = "table table-sm table-dark";
  const body = document.createElement("tbody");
  const rows = Array.isArray(data)
    ? data.map((item, index) => [String(index + 1), item])
    : Object.entries(data || {});
  if (!rows.length) rows.push(["status", "No records reported"]);
  for (const [key, value] of rows) {
    const row = document.createElement("tr");
    const name = document.createElement("th");
    const detail = document.createElement("td");
    name.textContent = String(key);
    detail.textContent = value === null || value === undefined || value === "" ? "Unknown" :
      typeof value === "object" ? JSON.stringify(value) : String(value);
    row.append(name, detail);
    body.appendChild(row);
  }
  table.appendChild(body);
  section.appendChild(table);
  return section;
}

async function refreshAdminReports() {
  ui.adminReport.textContent = "Loading operations reports…";
  const reports = await Promise.all([
    getJSON("/admin/metrics"),
    getJSON("/admin/providers"),
    getJSON("/admin/models/catalog"),
    getJSON("/admin/tasks"),
    getJSON("/admin/hardware"),
  ]);
  ui.adminReport.replaceChildren(
    renderReportSection("Runtime metrics", reports[0]),
    renderReportSection("Providers", reports[1]),
    renderReportSection("Model catalog", reports[2]),
    renderReportSection("Task inventory", { retained: `${reports[3].length} task(s)` }),
    renderReportSection("Hardware", reports[4]),
  );
  renderTaskQueue(reports[3]);
}

async function refreshTaskQueue() {
  const [tasks, metrics] = await Promise.all([
    getJSON("/admin/tasks"),
    getJSON("/admin/metrics"),
  ]);
  renderTaskQueue(tasks);
  const metricsSection = ui.adminReport.firstElementChild;
  if (metricsSection) {
    ui.adminReport.replaceChild(renderReportSection("Runtime metrics", metrics), metricsSection);
  }
}

function renderTaskQueue(tasks) {
  ui.taskQueue.replaceChildren();
  if (!tasks.length) {
    const empty = document.createElement("p");
    empty.className = "text-muted small";
    empty.textContent = "No queued tasks.";
    ui.taskQueue.appendChild(empty);
    return;
  }
  for (const task of tasks) {
    const card = document.createElement("article");
    card.className = "task-card";
    const heading = document.createElement("div");
    heading.className = "task-card-heading";
    const status = document.createElement("strong");
    const selections = [task.agent, task.skill, task.personality].filter(Boolean).join(" · ");
    status.textContent = `${task.status} · ${task.model || "local model"}${selections ? ` · ${selections}` : ""}`;
    const id = document.createElement("small");
    id.textContent = task.id;
    heading.append(status, id);
    const timestamps = document.createElement("small");
    timestamps.className = "task-card-timestamps";
    timestamps.textContent = `Created ${formatTaskTimestamp(task.created_at)} · Updated ${formatTaskTimestamp(task.updated_at)}`;
    const prompt = document.createElement("p");
    prompt.textContent = `${task.prompt}${task.prompt_truncated ? " …" : ""}`;
    card.append(heading, timestamps, prompt);
    if (task.result) {
      const result = document.createElement("pre");
      result.textContent = `${task.result}${task.result_truncated ? " …" : ""}`;
      card.appendChild(result);
    }
    if (task.result_storage_truncated) {
      const limitNote = document.createElement("p");
      limitNote.className = "text-muted small";
      limitNote.textContent = "Stored output was capped at 200,000 characters.";
      card.appendChild(limitNote);
    }
    if (task.error) {
      const error = document.createElement("p");
      error.className = "text-warning small";
      error.textContent = task.error;
      card.appendChild(error);
    }
    const actions = document.createElement("div");
    actions.className = "task-card-actions";
    if (task.result_truncated && !task.result_storage_truncated && task.status === "SUCCEEDED") {
      const viewResult = document.createElement("button");
      viewResult.type = "button";
      viewResult.className = "btn btn-outline-secondary btn-sm";
      viewResult.textContent = "Load full result";
      viewResult.addEventListener("click", async () => {
        viewResult.disabled = true;
        try {
          const fullTask = await getJSON(`/admin/tasks/${encodeURIComponent(task.id)}`);
          const fullResult = document.createElement("pre");
          fullResult.textContent = fullTask.result || "No result stored.";
          card.querySelector("pre")?.replaceWith(fullResult);
        } catch (error) {
          showError(error.message);
          viewResult.disabled = false;
        }
      });
      actions.appendChild(viewResult);
    }
    const addAction = (label, action, method = "POST") => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn btn-outline-secondary btn-sm";
      button.textContent = label;
      button.addEventListener("click", async () => {
        button.disabled = true;
        try {
          if (method === "DELETE") await request(`/admin/tasks/${encodeURIComponent(task.id)}`, { method });
          else await postJSON(`/admin/tasks/${encodeURIComponent(task.id)}/${action}`, {});
        await refreshTaskQueue();
        } catch (error) {
          showError(error.message);
          button.disabled = false;
        }
      });
      actions.appendChild(button);
    };
    if (task.status === "CREATED") addAction("Cancel", "cancel");
    if (task.status === "FAILED") addAction("Retry", "retry");
    if (["SUCCEEDED", "FAILED", "CANCELLED"].includes(task.status)) addAction("Delete", "", "DELETE");
    if (actions.childElementCount) card.appendChild(actions);
    ui.taskQueue.appendChild(card);
  }
}

function formatTaskTimestamp(value) {
  const timestamp = Number(value);
  if (!Number.isFinite(timestamp) || timestamp <= 0) return "Unknown";
  return new Date(timestamp * 1000).toLocaleString();
}

function formatUptime(seconds) {
  const total = Number(seconds);
  if (!Number.isFinite(total) || total < 0) return "Unknown";
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = Math.floor(total % 60);
  const parts = [];
  if (days) parts.push(`${days} day${days === 1 ? "" : "s"}`);
  if (hours) parts.push(`${hours} hr`);
  if (minutes) parts.push(`${minutes} min`);
  if (!parts.length || secs) parts.push(`${secs} sec`);
  return parts.join(" ");
}

function renderKeyValueTable(target, data) {
  target.replaceChildren();
  const entries = Object.entries(data || {});
  if (!entries.length) {
    const empty = document.createElement("p");
    empty.className = "text-muted small";
    empty.textContent = "No data reported.";
    target.appendChild(empty);
    return;
  }
  const table = document.createElement("table");
  table.className = "table table-sm table-dark";
  const body = document.createElement("tbody");
  for (const [key, value] of entries) {
    const row = document.createElement("tr");
    const name = document.createElement("th");
    const detail = document.createElement("td");
    name.textContent = String(key).replace(/([A-Z])/g, " $1").replace(/^/, (m) => m.charAt(0).toUpperCase() + m.slice(1));
    name.style.width = "42%";
    name.style.color = "var(--muted)";
    name.style.fontWeight = "500";
    name.style.fontSize = "11px";
    detail.textContent = value === null || value === undefined || value === "" ? "Unknown" :
      typeof value === "object" ? JSON.stringify(value) : String(value);
    detail.style.fontSize = "11px";
    row.append(name, detail);
    body.appendChild(row);
  }
  table.appendChild(body);
  target.appendChild(table);
}

function setMetric(id, value, label) {
  const el = byId(id);
  if (!el) return;
  el.textContent = value === null || value === undefined || value === "" ? "—" : value;
}

function renderReports(report) {
  const updated = report.generated_at != null ? new Date(Number(report.generated_at) * 1000).toLocaleString() : "—";
  byId("reportUpdatedAt").textContent = updated;

  const metrics = report.metrics || {};
  setMetric("metricTasks", metrics.total_tasks, "Tasks");
  setMetric("metricSessions", metrics.stored_sessions, "Sessions");
  setMetric("metricModels", metrics.configured_local_models, "Models");
  setMetric("metricUptime", formatUptime(metrics.uptime_seconds), "Uptime");
  setMetric("metricAgents", metrics.available_agent_roles, "Agent Roles");
  setMetric("metricSkills", "—", "Skills");

  const system = report.version || {};
  const systemData = {
    version: system.version,
    api_version: report.api_version,
    api_health: metrics.api_health,
    database_health: metrics.database_health,
    job_queue_availability: metrics.job_queue_availability,
    task_database_health: metrics.task_database_health,
  };
  renderKeyValueTable(byId("reportSystem"), systemData);

  renderKeyValueTable(byId("reportHardware"), report.hardware || {});
  renderKeyValueTable(byId("reportProviders"), { providers: report.providers || [] });
  renderKeyValueTable(byId("reportModels"), { catalog: (report.models && report.models.catalog) || [] });

  const sessions = report.sessions || [];
  const sessionSummary = {
    count: sessions.length,
    latest: sessions.length ? sessions[0].session_id : "—",
    latest_preview: sessions.length ? sessions[0].preview : "—",
  };
  renderKeyValueTable(byId("reportSessions"), sessionSummary);

  renderKeyValueTable(byId("reportConfig"), report.config || {});
}

async function refreshReports() {
  byId("reportUpdatedAt").textContent = "Refreshing…";
  try {
    const report = await getJSON("/admin/report");
    renderReports(report);
  } catch (error) {
    showError(error.message);
    byId("reportUpdatedAt").textContent = "Refresh failed";
  }
}

ui.queueTaskBtn.addEventListener("click", async () => {
  if (!ui.maxTokensInput.checkValidity()) {
    ui.maxTokensInput.reportValidity();
    return;
  }
  if (!ui.promptInput.checkValidity()) {
    ui.promptInput.reportValidity();
    return;
  }
  const run = payload();
  if (!run.prompt) return;
  const body = {
    prompt: run.prompt,
    model: run.model,
    temperature: run.temperature,
    max_tokens: run.max_tokens,
    system: run.system,
    personality: run.personality,
    agent: run.agent,
    skill: run.skill,
  };
  ui.queueTaskBtn.disabled = true;
  try {
    await postJSON("/admin/tasks", body);
    ui.promptInput.value = "";
    await refreshAdminReports();
  } catch (error) {
    showError(error.message);
  } finally {
    ui.queueTaskBtn.disabled = false;
  }
});

async function saveRunDefaults() {
  if (!ui.maxTokensInput.checkValidity()) {
    ui.maxTokensInput.reportValidity();
    return;
  }
  try {
    await postJSON("/config", {
      model: ui.modelSelect.value || null,
      temperature: Number(ui.tempRange.value),
      max_tokens: Number(ui.maxTokensInput.value),
    });
    ui.connectionLabel.textContent = "Run defaults saved";
  } catch (error) {
    showError(error.message);
  }
}
ui.saveConfigBtn.addEventListener("click", saveRunDefaults);

async function downloadModel() {
  const url = ui.downloadUrl.value.trim();
  if (!ui.downloadUrl.checkValidity()) {
    ui.downloadUrl.reportValidity();
    return;
  }
  ui.downloadModelBtn.disabled = true;
  ui.downloadStatus.textContent = "Downloading…";
  try {
    const result = await postJSON("/models/download", {
      url,
      filename: ui.downloadFilename.value.trim() || null,
    });
    ui.downloadStatus.textContent = `Saved ${result.filename} (${result.bytes} bytes).`;
    await refreshAdminReports().catch(() => {});
  } catch (error) {
    ui.downloadStatus.textContent = `Download failed: ${error.message}`;
  } finally {
    ui.downloadModelBtn.disabled = false;
  }
}
ui.downloadModelBtn.addEventListener("click", downloadModel);
ui.refreshAdminBtn.addEventListener("click", () => {
  refreshAdminReports().catch((error) => {
    ui.adminReport.textContent = `Unable to load protected operations reports: ${error.message}`;
  });
});
ui.refreshReportsBtn.addEventListener("click", () => refreshReports());

async function refreshSessions() {
  try {
    const sessions = await getJSON("/sessions");
    ui.sessionCount.textContent = sessions.length;
    ui.sessionList.replaceChildren();
    if (!sessions.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state text-muted small p-2";
      empty.textContent = "No sessions yet.";
      ui.sessionList.appendChild(empty);
      return;
    }
    for (const session of sessions) {
      const item = document.createElement("div");
      item.className = `session-item${session.session_id === state.sessionId ? " active" : ""}`;
      const openButton = document.createElement("button");
      openButton.type = "button";
      openButton.className = "session-open";
      const title = document.createElement("b");
      const summary = document.createElement("small");
      title.textContent = session.preview || "Untitled session";
      summary.textContent = `${session.session_id.slice(0, 8)} · ${session.turns} turns`;
      openButton.append(title, summary);
      openButton.addEventListener("click", () => loadSession(session.session_id));
      const removeButton = document.createElement("button");
      removeButton.type = "button";
      removeButton.className = "session-delete";
      removeButton.textContent = "Delete";
      removeButton.setAttribute("aria-label", `Delete session ${session.session_id.slice(0, 8)}`);
      removeButton.addEventListener("click", () => deleteSession(session.session_id));
      item.append(openButton, removeButton);
      ui.sessionList.appendChild(item);
    }
  } catch (error) {
    ui.sessionList.textContent = `Unable to load sessions: ${error.message}`;
  }
}

async function loadSession(id) {
  try {
    const data = await getJSON(`/sessions/${encodeURIComponent(id)}`);
    state.sessionId = id;
    ui.sessionIdTag.textContent = `session:${id.slice(0, 8)}`;
    ui.transcript.replaceChildren();
    for (const message of data.history || []) {
      addMessage(message.role === "user" ? "user" : "assistant", message.content);
    }
    await refreshSessions();
  } catch (error) {
    showError(error.message);
  }
}

async function deleteSession(id) {
  try {
    await request(`/sessions/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (state.sessionId === id) newSession();
    await refreshSessions();
  } catch (error) {
    showError(error.message);
  }
}

function newSession() {
  state.sessionId = null;
  ui.sessionIdTag.textContent = "session:new";
  ui.transcript.replaceChildren();
  const welcome = document.createElement("div");
  welcome.className = "welcome-card text-center";
  const heading = document.createElement("h3");
  heading.textContent = "New engineering session.";
  const description = document.createElement("p");
  description.textContent = "Choose a configuration and describe the bounded task you want ZCoder to execute.";
  welcome.append(heading, description);
  ui.transcript.appendChild(welcome);
  refreshSessions();
}
ui.newSessionBtn.addEventListener("click", newSession);

function payload() {
  return {
    prompt: ui.promptInput.value.trim(),
    session_id: state.sessionId,
    model: ui.modelSelect.value || undefined,
    temperature: Number(ui.tempRange.value),
    max_tokens: Number(ui.maxTokensInput.value),
    system: ui.systemPrompt.value.trim() || null,
    personality: ui.personalitySelect.value || null,
    agent: ui.agentSelect.value || null,
    skill: ui.skillSelect.value || null,
  };
}

async function runNonStreaming(body) {
  const data = await postJSON("/chat", body);
  state.sessionId = data.session_id;
  ui.sessionIdTag.textContent = `session:${data.session_id.slice(0, 8)}`;
  if (!data.response?.trim()) throw new Error("The local model returned an empty response.");
  addMessage("assistant", data.response, `${data.model} · completed`);
}

async function runStreaming(body) {
  const response = await fetch(apiUrl("/chat/stream"), {
    method: "POST",
    headers: apiHeaders(),
    body: JSON.stringify(body),
  });
  if (!response.ok) await decodeResponse(response, "stream");
  if (!response.body) throw new Error("Streaming is unavailable in this browser.");
  const bubble = addMessage("assistant", "");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let full = "";
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
    const frames = buffer.split(/\r?\n\r?\n/);
    buffer = frames.pop() || "";
    for (const frame of frames) {
      for (const line of frame.split(/\r?\n/)) {
        if (!line.startsWith("data:")) continue;
        const event = JSON.parse(line.slice(5).trim());
        if (event.type === "token") {
          full += event.text || "";
          renderLite(bubble, full);
        } else if (event.type === "done") {
          state.sessionId = event.session_id;
          ui.sessionIdTag.textContent = `session:${event.session_id.slice(0, 8)}`;
        } else if (event.type === "error") {
          throw new Error(event.message || "The stream failed.");
        }
      }
    }
    if (done) break;
  }
  if (!full.trim()) throw new Error("The local model returned an empty response.");
}

ui.chatForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (state.busy) return;
  if (!state.online) {
    openConnection();
    return;
  }
  const body = payload();
  if (!body.prompt) return;
  addMessage("user", body.prompt);
  ui.promptInput.value = "";
  setBusy(true);
  try {
    if (ui.streamToggle.checked) await runStreaming(body);
    else await runNonStreaming(body);
    await refreshSessions();
  } catch (error) {
    showError(error.message || String(error));
  } finally {
    setBusy(false);
    ui.promptInput.focus();
  }
});

ui.promptInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    ui.chatForm.requestSubmit();
  }
});
ui.tempRange.addEventListener("input", () => { ui.tempVal.textContent = Number(ui.tempRange.value).toFixed(2); });
ui.themeToggle.addEventListener("change", () => applyTheme(ui.themeToggle.checked ? "dark" : "light"));
ui.refreshSectorsBtn.addEventListener("click", async () => {
  try {
    await refreshSectors();
  } catch (error) {
    showError(error.message);
  }
});
document.querySelectorAll(".starter").forEach((button) => {
  button.addEventListener("click", () => {
    ui.promptInput.value = button.dataset.prompt || "";
    ui.promptInput.focus();
  });
});

async function bootstrap() {
  setConnection(false, "API offline");
  try {
    await getJSON("/health");
    setConnection(true, "API connected");
    await Promise.all([loadCapabilities(), refreshSessions(), refreshReports()]);
    refreshAdminReports().then(() => {
      if (state.adminRefreshTimer === null) {
        state.adminRefreshTimer = window.setInterval(() => {
          if (state.online) refreshTaskQueue().catch(() => {});
        }, 3000);
      }
    }).catch((error) => {
      ui.adminReport.textContent = `Unable to load protected operations reports: ${error.message}`;
    });
  } catch (error) {
    setConnection(false, `API unreachable · ${error.message}`);
    console.warn("ZCoder backend connection failed", error);
  }
}

document.querySelectorAll('.app-sidebar a[href^="#"]:not([data-bs-toggle])').forEach((link) => {
  link.addEventListener("click", (event) => {
    const target = document.querySelector(link.getAttribute("href"));
    if (target) {
      event.preventDefault();
      target.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  });
});

applyTheme(localStorage.getItem("zcoder-theme") || "dark");
bootstrap();
setInterval(() => {
  if (state.online) {
    refreshSectors().catch(() => {});
    refreshSessions();
  }
}, 30000);
