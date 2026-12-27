const state = {
  chatId: localStorage.getItem("agent-core-chat") || "",
  busy: false,
  poll: null,
  debug: localStorage.getItem("agent-core-debug") === "1",
  model: localStorage.getItem("agent-core-model") || "",
  slashIndex: 0,
  slashItems: [],
  status: null,
  skills: [],
  chats: [],
};

const $ = (id) => document.getElementById(id);

async function api(path, options) {
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || data.message || "Request failed");
  return data;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function setChatId(id) {
  state.chatId = id || "";
  if (state.chatId) localStorage.setItem("agent-core-chat", state.chatId);
  else localStorage.removeItem("agent-core-chat");
}

function modelLabel() {
  const status = state.status || {};
  if (!state.model) return `light · ${status.fast || "fast"}`;
  if (state.model === status.heavy) return `heavy · ${status.heavy}`;
  if (state.model === status.backup) return `backup · ${status.backup}`;
  return state.model;
}

function applyDebug() {
  document.body.classList.toggle("debug-on", state.debug);
  $("debug").hidden = !state.debug;
  if (state.debug) refreshLogs().catch(() => {});
}

function setDebug(on) {
  state.debug = Boolean(on);
  localStorage.setItem("agent-core-debug", state.debug ? "1" : "0");
  applyDebug();
}

function setModel(model) {
  state.model = model || "";
  localStorage.setItem("agent-core-model", state.model);
  $("model-label").textContent = `Model: ${modelLabel()}`;
}

function emptyState() {
  return `
      <div class="empty" id="empty">
        <img src="/static/agento-icon.svg" alt="Agento">
        <h2>How can I help?</h2>
        <p>Ask Agento in plain language. Type / for Telegram, skills, models, and debug.</p>
        <div class="hints">
          <button type="button" class="hint">Remind me in 20 minutes to check the workspace.</button>
          <button type="button" class="hint">What timers are waiting?</button>
          <button type="button" class="hint">List the files in the workspace.</button>
        </div>
      </div>`;
}

function parseStamp(value) {
  if (!value) return null;
  const text = String(value).trim();
  const iso = text.includes("T") ? text : `${text.replace(" ", "T")}Z`;
  const date = new Date(iso.endsWith("Z") || /[+-]\d\d:\d\d$/.test(iso) ? iso : `${iso}Z`);
  return Number.isNaN(date.getTime()) ? null : date;
}

function relativeAge(value) {
  const date = parseStamp(value);
  if (!date) return "";
  const seconds = Math.max(0, (Date.now() - date.getTime()) / 1000);
  if (seconds < 60) return "just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return minutes === 1 ? "1 min" : `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return hours === 1 ? "1 h" : `${hours} h`;
  const days = Math.floor(hours / 24);
  if (days < 7) return days === 1 ? "1 day" : `${days} days`;
  const weeks = Math.floor(days / 7);
  if (weeks < 5) return weeks === 1 ? "1 week" : `${weeks} weeks`;
  const months = Math.max(1, Math.floor(days / 30));
  return months === 1 ? "1 month" : `${months} months`;
}

function clockTime(value) {
  const date = parseStamp(value) || new Date();
  return date.toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function messageMarkup(message) {
  const who = message.who === "person" ? "You" : "Agento";
  const kind = message.who === "person" ? "person" : "agent";
  const stamp = message.created_at || "";
  const when = clockTime(stamp);
  return `<article class="msg ${kind}"><div class="meta"><div class="who">${who}</div><time class="when" datetime="${escapeHtml(stamp)}">${escapeHtml(when)}</time></div><div class="bubble">${escapeHtml(message.text)}</div></article>`;
}

function renderMessages(messages) {
  const thread = $("thread");
  if (!messages.length) {
    thread.innerHTML = emptyState();
    return;
  }
  thread.innerHTML = messages.map(messageMarkup).join("");
  thread.scrollTop = thread.scrollHeight;
}

function workingMarkup() {
  return `<span class="dots" aria-hidden="true"><i></i><i></i><i></i></span> Working`;
}

function showLoading(label) {
  $("thread").innerHTML = `
    <div class="loading" role="status">
      <span class="spinner" aria-hidden="true"></span>
      <p>${escapeHtml(label)}</p>
    </div>`;
}

function setBusy(on) {
  state.busy = on;
  const send = $("send");
  send.disabled = on;
  send.textContent = "Send";
  send.setAttribute("aria-label", "Send");
}

function addPending(prompt) {
  const thread = $("thread");
  if ($("empty") || thread.querySelector(".loading")) thread.innerHTML = "";
  const now = new Date().toISOString();
  thread.insertAdjacentHTML(
    "beforeend",
    `${messageMarkup({ who: "person", text: prompt, created_at: now })}
     <article class="msg agent pending" id="pending"><div class="meta"><div class="who">Agento</div><time class="when" datetime="${escapeHtml(now)}">${escapeHtml(clockTime(now))}</time></div><div class="bubble">${workingMarkup()}</div></article>`
  );
  thread.scrollTop = thread.scrollHeight;
}

function note(text) {
  const thread = $("thread");
  if ($("empty")) thread.innerHTML = "";
  thread.insertAdjacentHTML(
    "beforeend",
    messageMarkup({ who: "agent", text, created_at: new Date().toISOString() })
  );
  thread.scrollTop = thread.scrollHeight;
}

let lastChats = "";

function unreadTotal() {
  return (state.chats || []).reduce((sum, chat) => sum + (Number(chat.unread) || 0), 0);
}

function updateSessionState(title, chat) {
  const open = Boolean(state.chatId);
  const age = chat ? relativeAge(chat.updated_at || chat.created_at) : "";
  const when = chat ? clockTime(chat.updated_at || chat.created_at) : "";
  const label = open ? `Session open · ${title || "Chat"}` : "No session open";
  $("session-state").textContent = open && when ? `${label} · ${when}` : label;
  $("status-session").textContent = open && age ? `${label} · ${age}` : label;
  const unread = unreadTotal();
  $("status-unread").textContent = unread === 1 ? "1 unread" : `${unread} unread`;
}

async function refreshChats() {
  const chats = await api("/api/chats");
  state.chats = chats;
  const stamp = JSON.stringify(
    chats.map((chat) => [
      chat.id,
      chat.title,
      chat.updated_at,
      chat.created_at,
      chat.unread,
      chat.id === state.chatId,
      Math.floor(Date.now() / 60000),
    ])
  );
  if (stamp !== lastChats) {
    lastChats = stamp;
    $("chat-list").innerHTML = chats
      .map((chat) => {
        const unread = Number(chat.unread) || 0;
        const badge = unread
          ? `<span class="unread" title="${unread} unread">${unread}</span>`
          : "";
        const age = relativeAge(chat.updated_at || chat.created_at);
        const when = clockTime(chat.updated_at || chat.created_at);
        return `
      <div class="chat-item ${chat.id === state.chatId ? "on" : ""}">
        <button type="button" data-open="${escapeHtml(chat.id)}" title="${escapeHtml(when)}">
          <span class="chat-title">${escapeHtml(chat.title)}</span>
          <span class="chat-age">${escapeHtml(age)}</span>
        </button>
        ${badge}
        <button type="button" class="drop" data-drop="${escapeHtml(chat.id)}" aria-label="Delete chat">×</button>
      </div>`;
      })
      .join("");
  }
  const current = chats.find((chat) => chat.id === state.chatId);
  updateSessionState(current ? current.title : $("chat-title").textContent, current);
}

async function openChat(chatId, options) {
  if (!options || options.loading !== false) showLoading("Opening session");
  const chat = await api(`/api/chats/${chatId}`);
  setChatId(chat.id);
  $("chat-title").textContent = chat.title;
  renderMessages(chat.messages || []);
  await refreshChats();
  document.body.classList.remove("nav-open");
}

function newChat() {
  setChatId("");
  $("chat-title").textContent = "New chat";
  renderMessages([]);
  updateSessionState("New chat");
  refreshChats().catch(() => {});
  document.body.classList.remove("nav-open");
  $("prompt").focus();
}

async function refreshStatus() {
  state.status = await api("/api/status");
  $("watch-label").textContent = state.status.telegram
    ? "Telegram on"
    : state.status.watch
      ? "Timers on"
      : "Timers off";
  $("model-label").textContent = `Model: ${modelLabel()}`;
}

async function refreshLogs() {
  if (!state.debug) return;
  const logs = await api("/api/logs");
  $("debug-log").textContent = logs
    .map((line) => `${line.time}  ${line.level.padEnd(7)} ${line.name}  ${line.message}`)
    .join("\n") || "No log lines yet.";
  $("debug-log").scrollTop = $("debug-log").scrollHeight;
}

async function refreshSkills() {
  state.skills = await api("/api/skills");
}

function commandCatalog() {
  const status = state.status || {};
  return [
    { id: "help", label: "/help", detail: "Show slash commands" },
    { id: "debug", label: "/debug", detail: state.debug ? "Hide the log box" : "Show the log box" },
    { id: "telegram", label: "/telegram", detail: "Start the Telegram bot" },
    { id: "skills", label: "/skills", detail: "List skills, or pick one to use" },
    { id: "add-skill", label: "/add-skill", detail: "Add a new skill" },
    { id: "model", label: "/model", detail: "Choose light, heavy, or backup" },
    { id: "model-fast", label: "/model light", detail: status.fast || "Everyday model" },
    { id: "model-heavy", label: "/model heavy", detail: status.heavy || "Heavy model" },
    { id: "model-backup", label: "/model backup", detail: status.backup || "Backup model" },
    { id: "timers", label: "/timers", detail: "Ask what is scheduled" },
  ];
}

function slashQuery() {
  const value = $("prompt").value;
  if (!value.startsWith("/")) return null;
  return value.slice(1).toLowerCase();
}

function renderSlash() {
  const query = slashQuery();
  const box = $("slash");
  if (query === null) {
    box.hidden = true;
    state.slashItems = [];
    return;
  }
  const items = commandCatalog().filter((item) =>
    `${item.label} ${item.detail}`.toLowerCase().includes(query)
  );
  state.slashItems = items;
  state.slashIndex = Math.min(state.slashIndex, Math.max(items.length - 1, 0));
  box.hidden = items.length === 0;
  box.innerHTML = items
    .map(
      (item, index) => `
      <button type="button" class="${index === state.slashIndex ? "on" : ""}" data-slash="${item.id}">
        ${escapeHtml(item.label)}<br><small>${escapeHtml(item.detail)}</small>
      </button>`
    )
    .join("");
  const active = box.querySelector("button.on");
  if (active) active.scrollIntoView({ block: "nearest" });
}

async function runSlash(id) {
  $("slash").hidden = true;
  $("prompt").value = "";
  $("prompt").style.height = "auto";
  if (id === "help") {
    note(commandCatalog().map((item) => `${item.label} — ${item.detail}`).join("\n"));
    return;
  }
  if (id === "debug") {
    setDebug(!state.debug);
    note(state.debug ? "Debug logs are on." : "Debug logs are off.");
    return;
  }
  if (id === "telegram") {
    try {
      const data = await api("/api/telegram/start", { method: "POST" });
      note(data.message);
      await refreshStatus();
    } catch (error) {
      note(error.message);
    }
    return;
  }
  if (id === "skills") {
    await refreshSkills();
    if (!state.skills.length) {
      note("No skills are installed. Use /add-skill to add one.");
      return;
    }
    note(
      "Skills:\n" +
        state.skills.map((skill) => `- ${skill.name}: ${skill.description}`).join("\n") +
        "\n\nSay the skill name in a message to use it."
    );
    return;
  }
  if (id === "add-skill") {
    $("skill-modal").hidden = false;
    $("skill-status").textContent = "";
    $("skill-name").focus();
    return;
  }
  if (id === "model") {
    note("Choose a model with /model light, /model heavy, or /model backup.");
    return;
  }
  if (id === "model-fast") {
    setModel("");
    note(`This chat will use the light model, ${state.status?.fast || "fast"}.`);
    return;
  }
  if (id === "model-heavy") {
    setModel(state.status?.heavy || "");
    note(`This chat will use the heavy model, ${state.model}.`);
    return;
  }
  if (id === "model-backup") {
    setModel(state.status?.backup || "");
    note(`This chat will use the backup model, ${state.model}.`);
    return;
  }
  if (id === "timers") {
    await sendPrompt("What timers are waiting?");
  }
}

async function pollTurn(jobId) {
  const job = await api(`/api/turns/${jobId}`);
  if (state.debug) refreshLogs().catch(() => {});
  if (job.status === "running") return;
  clearInterval(state.poll);
  state.poll = null;
  setBusy(false);
  if (job.status === "error") {
    const pending = $("pending");
    if (pending) pending.querySelector(".bubble").textContent = job.error;
    return;
  }
  setChatId(job.chat_id);
  await openChat(job.chat_id, { loading: false });
}

async function sendPrompt(prompt) {
  prompt = (prompt || "").trim();
  if (!prompt || state.busy) return;
  if (prompt.startsWith("/")) {
    const match = commandCatalog().find(
      (item) => item.label.toLowerCase() === prompt.toLowerCase()
    );
    if (match) {
      await runSlash(match.id);
      return;
    }
  }
  setBusy(true);
  $("prompt").value = "";
  $("slash").hidden = true;
  addPending(prompt);
  try {
    const job = await api("/api/messages", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        prompt,
        chat_id: state.chatId,
        model: state.model,
      }),
    });
    state.poll = setInterval(() => pollTurn(job.id).catch(showError), 800);
    await pollTurn(job.id);
  } catch (error) {
    showError(error);
  }
}

function showError(error) {
  clearInterval(state.poll);
  state.poll = null;
  setBusy(false);
  const pending = $("pending");
  if (pending) pending.querySelector(".bubble").textContent = error.message;
}

function bind() {
  $("new-chat").addEventListener("click", newChat);
  $("menu").addEventListener("click", () => document.body.classList.toggle("nav-open"));
  $("debug-close").addEventListener("click", () => setDebug(false));
  $("composer").addEventListener("submit", (event) => {
    event.preventDefault();
    if (!$("slash").hidden && state.slashItems[state.slashIndex]) {
      runSlash(state.slashItems[state.slashIndex].id);
      return;
    }
    sendPrompt($("prompt").value);
  });
  $("prompt").addEventListener("keydown", (event) => {
    if (!$("slash").hidden && state.slashItems.length) {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        state.slashIndex = (state.slashIndex + 1) % state.slashItems.length;
        renderSlash();
        return;
      }
      if (event.key === "ArrowUp") {
        event.preventDefault();
        state.slashIndex = (state.slashIndex - 1 + state.slashItems.length) % state.slashItems.length;
        renderSlash();
        return;
      }
      if (event.key === "Escape") {
        $("slash").hidden = true;
        return;
      }
    }
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      if (!$("slash").hidden && state.slashItems[state.slashIndex]) {
        runSlash(state.slashItems[state.slashIndex].id);
        return;
      }
      sendPrompt($("prompt").value);
    }
  });
  $("prompt").addEventListener("input", () => {
    $("prompt").style.height = "auto";
    $("prompt").style.height = `${Math.min($("prompt").scrollHeight, 180)}px`;
    state.slashIndex = 0;
    renderSlash();
  });
  $("slash").addEventListener("click", (event) => {
    const button = event.target.closest("[data-slash]");
    if (button) runSlash(button.dataset.slash);
  });
  $("thread").addEventListener("click", (event) => {
    if (event.target.classList.contains("hint")) sendPrompt(event.target.textContent);
  });
  $("chat-list").addEventListener("click", async (event) => {
    const open = event.target.dataset.open;
    const drop = event.target.dataset.drop;
    if (open) await openChat(open);
    if (drop) {
      await api(`/api/chats/${drop}`, { method: "DELETE" });
      if (state.chatId === drop) newChat();
      else await refreshChats();
    }
  });
  $("skill-cancel").addEventListener("click", () => {
    $("skill-modal").hidden = true;
  });
  $("skill-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const skill = await api("/api/skills", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: $("skill-name").value,
          description: $("skill-desc").value,
          body: $("skill-body").value,
        }),
      });
      $("skill-modal").hidden = true;
      $("skill-form").reset();
      note(`Saved skill ${skill.name}.`);
    } catch (error) {
      $("skill-status").textContent = error.message;
    }
  });
}

bind();
applyDebug();
showLoading("Loading sessions");
refreshStatus().catch(() => {});
refreshSkills().catch(() => {});
refreshChats()
  .then(async () => {
    if (!state.chatId) {
      renderMessages([]);
      return;
    }
    try {
      await openChat(state.chatId);
    } catch {
      newChat();
    }
  })
  .catch(() => newChat());
setInterval(() => {
  refreshStatus().catch(() => {});
  refreshChats().catch(() => {});
  refreshLogs().catch(() => {});
}, 4000);
