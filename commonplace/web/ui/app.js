// Commonplace: every agent chat on your machines, and talking to them. Phone first.
//
// Screens (URL fragment): #/ chats, #/chat/<id> one chat, #/instellingen computers,
// notifications and account. Data: /api/live/* (list, thread, send, SSE stream). Nothing here
// ever asks for a model: a chat answers with the model it already has on its host.

const root = document.getElementById("root");
const STALE_DAYS = 7;
const PAGE = 50;

const state = {
  me: null,
  hosts: [],
  rev: 0,
  view: "all", // all | orchestrators | archived
  q: "",
  list: null, // {attention, threads, total, next, counts}
  loaded: PAGE,
  chat: null, // {thread, items: Map, outbox: Map, fetch, more}
  stream: null,
  streamFor: undefined,
  reloadTimer: 0,
  notice: "",
};

// ── helpers ────────────────────────────────────────────────────────────
const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

class ApiError extends Error {
  constructor(status, body) {
    super((body && body.error) || `HTTP ${status}`);
    this.status = status;
    this.body = body || {};
  }
}

async function api(path, { method = "GET", body } = {}) {
  const response = await fetch(path, {
    method,
    credentials: "same-origin",
    cache: "no-store",
    // The gateway's CSRF guard wants JSON on every write, even an empty one.
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  try {
    data = response.status === 204 ? {} : await response.json();
  } catch {
    data = null;
  }
  if (!response.ok) throw new ApiError(response.status, data);
  return data;
}

function ago(iso) {
  const t = Date.parse(iso || "");
  if (!t) return "";
  const s = Math.max(0, (Date.now() - t) / 1000);
  if (s < 60) return "nu";
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} u`;
  if (s < 2 * 86400) return "gisteren";
  if (s < 30 * 86400) return `${Math.floor(s / 86400)} d`;
  return new Date(t).toLocaleDateString("nl-NL", { day: "numeric", month: "short", year: "numeric" });
}

const silentDays = (thread) => {
  const t = Date.parse(thread.updated_at || "");
  return t ? Math.floor((Date.now() - t) / 86400000) : Infinity;
};

const STATUS = {
  running: "bezig",
  waiting: "wacht",
  idle: "klaar",
  settled: "afgerond",
  error: "fout",
  unknown: "onbekend",
};

const host = (name) => state.hosts.find((h) => h.host === name);
const hostLabel = (name) => host(name)?.label || name;
const chatHref = (id) => `#/chat/${encodeURIComponent(id)}`;

// The stream and a request's answer race: keep whichever version of a row is newer.
function keepNewer(map, row) {
  const known = map.get(row.id);
  if (!known || (known.rev ?? 0) <= (row.rev ?? 0)) map.set(row.id, row);
}

function badges(t) {
  const out = [];
  if (t.signal === "NEEDS-JEFFREY") out.push('<span class="badge ask">Vraagt je iets</span>');
  else if (t.signal === "DONE") out.push('<span class="badge done">Klaar</span>');
  if (t.orchestrator) out.push('<span class="badge orch">Orchestrator</span>');
  if (t.pinned) out.push('<span class="badge pin" title="Vastgepind">Vast</span>');
  if (t.source === "claude-code") out.push('<span class="badge ro">Alleen lezen</span>');
  return out.join("");
}

// ── chat list ──────────────────────────────────────────────────────────
function row(t) {
  const line = t.signal && t.signal_text ? `${t.signal === "NEEDS-JEFFREY" ? "Vraag: " : ""}${t.signal_text}` : t.last_text;
  return `<li><a class="row" href="${chatHref(t.id)}" data-id="${esc(t.id)}">
    <span class="dot st-${esc(t.status)}" aria-label="${esc(STATUS[t.status] || t.status)}"></span>
    <span class="main">
      <span class="top"><span class="title">${esc(t.title || "Zonder titel")}</span><span class="when">${esc(ago(t.updated_at))}</span></span>
      <span class="meta">${badges(t)}<span>${esc([t.project, hostLabel(t.host)].filter(Boolean).join(" · "))}</span></span>
      ${line ? `<span class="last">${esc(line)}</span>` : ""}
    </span></a></li>`;
}

function listView() {
  const l = state.list;
  const counts = l?.counts || {};
  const chip = (view, label) =>
    `<button type="button" class="chip${state.view === view ? " on" : ""}" data-view="${view}">${label}${counts[view] !== undefined ? ` <span>${counts[view]}</span>` : ""}</button>`;
  const offline = state.hosts.filter((h) => !h.online);
  let body;
  if (!l) body = '<p class="empty" role="status">Chats laden…</p>';
  else if (!l.attention.length && !l.threads.length)
    body = state.q
      ? `<p class="empty">Niets gevonden voor “${esc(state.q)}”.</p>`
      : state.hosts.length
        ? '<p class="empty">Hier zijn nog geen chats.</p>'
        : '<p class="empty">Nog geen computers gekoppeld. <a href="#/instellingen">Koppel er een</a> en al je chats verschijnen hier.</p>';
  else
    body = `${l.attention.length ? `<h2>Voor jou en bezig</h2><ul class="rows" data-list="attention">${l.attention.map(row).join("")}</ul>` : ""}
      ${l.threads.length ? `<h2>${state.q ? `Gevonden (${l.total})` : state.view === "archived" ? "Archief" : state.view === "orchestrators" ? "Orchestrators" : "Alle chats"}</h2><ul class="rows" data-list="threads">${l.threads.map(row).join("")}</ul>` : ""}
      ${l.next !== null ? '<button type="button" class="more" data-more>Meer laden</button>' : ""}`;
  return `<header class="bar"><h1>Chats</h1><a class="icon" href="#/instellingen" aria-label="Instellingen">⚙︎</a></header>
    <main class="inbox">
      <form class="search" role="search" data-search><input type="search" name="q" value="${esc(state.q)}" placeholder="Zoek in alle chats" aria-label="Zoek in alle chats" autocomplete="off" enterkeyhint="search"></form>
      <nav class="chips" aria-label="Filter">${chip("all", "Alles")}${chip("orchestrators", "Orchestrators")}${chip("archived", "Archief")}</nav>
      ${offline.length ? `<p class="warn">${offline.map((h) => esc(h.label || h.host)).join(", ")} ${offline.length > 1 ? "zijn" : "is"} offline. Berichten wachten tot ${offline.length > 1 ? "ze terug zijn" : "hij terug is"}.</p>` : ""}
      ${state.notice ? `<p class="warn">${esc(state.notice)}</p>` : ""}
      ${body}
    </main>`;
}

let listSeq = 0;
async function loadList({ keep = false } = {}) {
  const params = new URLSearchParams({ view: state.view, limit: String(keep ? state.loaded : PAGE) });
  if (state.q) params.set("q", state.q);
  if (!keep) state.loaded = PAGE;
  const seq = ++listSeq;
  const data = await api(`/api/live/chats?${params}`);
  if (seq !== listSeq) return; // a newer list read (other search or filter) is on its way
  state.hosts = data.hosts;
  if (!state.stream) state.rev = data.rev;
  state.list = data;
  if (route().name === "list") paint();
}

async function loadMore() {
  const l = state.list;
  if (!l || l.next === null) return;
  const params = new URLSearchParams({ view: state.view, limit: String(PAGE), offset: String(l.next) });
  if (state.q) params.set("q", state.q);
  const seq = listSeq;
  const data = await api(`/api/live/chats?${params}`);
  if (seq !== listSeq || state.list !== l) return;
  l.threads.push(...data.threads);
  l.next = data.next;
  state.loaded = l.threads.length;
  paint();
}

function scheduleReload() {
  clearTimeout(state.reloadTimer);
  state.reloadTimer = setTimeout(() => loadList({ keep: true }).catch(() => {}), 2500);
}

function applyThreads(threads) {
  const l = state.list;
  if (!l) return;
  let structural = false;
  for (const t of threads) {
    const lists = [l.attention, l.threads];
    let found = false;
    for (const list of lists) {
      const i = list.findIndex((x) => x.id === t.id);
      if (i < 0) continue;
      found = true;
      const before = list[i];
      list[i] = t;
      const wasTop = list === l.attention;
      const isTop = t.signal === "NEEDS-JEFFREY" || t.pinned || t.status === "running" || t.status === "waiting";
      if (state.view === "all" && !state.q && wasTop !== isTop) structural = true;
      if (before.archived !== t.archived || before.orchestrator !== t.orchestrator) structural = true;
      const el = root.querySelector(`a.row[data-id="${CSS.escape(t.id)}"]`);
      if (el) el.parentElement.outerHTML = row(t);
    }
    if (!found) structural = true;
  }
  if (structural) scheduleReload();
}

// ── one chat ───────────────────────────────────────────────────────────
const KIND = { tool: "Tool", reasoning: "Denkt na", plan: "Plan", status: "Status", other: "Overig" };

function itemView(i) {
  const text = i.text || "";
  if (i.kind === "user") return `<div class="msg me"><p>${esc(text)}</p><time>${esc(ago(i.at))}</time></div>`;
  if (i.kind === "assistant") {
    const signal = /^\W*(NEEDS-JEFFREY|DONE|INFO):/i.exec(text)?.[1]?.toUpperCase();
    const cls = signal === "NEEDS-JEFFREY" ? " ask" : signal === "DONE" ? " done" : "";
    return `<div class="msg agent${cls}${i.state === "running" ? " live" : ""}"><p>${esc(text)}</p><time>${esc(ago(i.at))}</time></div>`;
  }
  const title = i.title || KIND[i.kind] || i.kind;
  const failed = i.state === "failed" ? " failed" : "";
  return `<details class="step${failed}"><summary>${esc(KIND[i.kind] || "Stap")}: ${esc(title)}${i.state === "running" ? " …" : ""}</summary>${text ? `<pre>${esc(text)}</pre>` : ""}</details>`;
}

const OUTBOX = {
  queued: "In de wachtrij",
  sending: "Wordt afgeleverd…",
  delivered: "Afgeleverd",
  failed: "Niet afgeleverd",
  cancelled: "Ingetrokken",
};

function outboxView(m, items) {
  // A delivered message shows up as the thread's own user message: show it once.
  if (m.state === "delivered" && items.some((i) => i.kind === "user" && (i.text || "").trim() === m.text.trim())) return "";
  if (m.state === "cancelled") return "";
  return `<div class="msg me pending ${esc(m.state)}"><p>${esc(m.text)}</p><small>${esc(OUTBOX[m.state] || m.state)}${m.state === "failed" && m.detail ? `: ${esc(m.detail)}` : ""}${m.state === "queued" ? ` · <button type="button" class="link" data-cancel="${m.id}">Intrekken</button>` : ""}</small></div>`;
}

function historyNote(c) {
  if (c.items.size) return "";
  const t = c.thread;
  if (c.fetch?.state === "failed" && c.fetch.detail === "old bridge")
    return `<p class="note">De bridge op ${esc(hostLabel(t.host))} is te oud om oudere geschiedenis op te halen. Koppel ${esc(hostLabel(t.host))} opnieuw in <a href="#/instellingen">Instellingen</a>.</p>`;
  if (c.fetch?.state === "failed") return `<p class="note">Geschiedenis ophalen lukte niet${c.fetch.detail ? `: ${esc(c.fetch.detail)}` : ""}.</p>`;
  if (c.fetch) return `<p class="note" role="status">Geschiedenis ophalen bij ${esc(hostLabel(t.host))}…</p>`;
  if (t.source === "claude-code") return '<p class="note">Nog geen berichten gezien in deze sessie.</p>';
  return '<p class="note">Nog geen berichten.</p>';
}

function agentLine(t) {
  const h = host(t.host);
  if (h && !h.online) return `${esc(h.label || h.host)} is offline. Je bericht wacht tot hij terug is.`;
  if (t.status === "running") return "Agent is bezig…";
  if (t.status === "waiting") return `Wacht${t.detail ? `: ${esc(t.detail)}` : ""}`;
  if (t.status === "error") return `Fout${t.detail ? `: ${esc(t.detail)}` : ""}`;
  return "";
}

function composer(t) {
  if (!t.can_send) {
    const url = host(t.host)?.t3_url;
    return `<div class="readonly"><p>Deze sessie draait buiten T3 en is hier alleen te lezen.</p>
      ${url ? `<a class="btn" href="${esc(url)}" target="_blank" rel="noopener">Verder in T3</a>` : `<button type="button" class="btn" data-t3>Verder in T3</button>`}</div>`;
  }
  return `<form class="composer" data-send>
      <textarea name="text" rows="1" placeholder="Bericht aan deze agent" aria-label="Bericht" enterkeyhint="send"></textarea>
      <button class="btn primary" aria-label="Versturen">Stuur</button>
    </form>`;
}

function chatView() {
  const c = state.chat;
  if (!c) return `<header class="bar"><a class="back" href="#/">‹ Chats</a></header><main class="chat"><p class="empty" role="status">Chat laden…</p></main>`;
  const t = c.thread;
  const items = [...c.items.values()].sort((a, b) => a.ordinal - b.ordinal || a.rev - b.rev);
  const children = t.children || [];
  const line = agentLine(t);
  return `<header class="bar chatbar">
      <a class="back" href="#/" aria-label="Terug naar chats">‹</a>
      <div class="who"><h1>${esc(t.title || "Zonder titel")}</h1>
        <p>${badges(t)}<span>${esc([hostLabel(t.host), t.model, STATUS[t.status] || t.status].filter(Boolean).join(" · "))}</span></p></div>
      <button type="button" class="icon${t.pinned ? " on" : ""}" data-pin aria-pressed="${t.pinned}" aria-label="${t.pinned ? "Losmaken" : "Vastpinnen"}">${t.pinned ? "★" : "☆"}</button>
    </header>
    <main class="chat" data-scroll>
      ${children.length ? `<details class="kids"><summary>Subagents (${children.length})</summary><ul class="rows">${children.map(row).join("")}</ul></details>` : ""}
      ${c.more ? '<button type="button" class="more" data-older>Oudere berichten</button>' : ""}
      ${historyNote(c)}
      <div class="msgs">${items.map(itemView).join("")}${[...c.outbox.values()].map((m) => outboxView(m, items)).join("")}</div>
    </main>
    <footer class="dock">${line ? `<p class="agentline st-${esc(t.status)}" role="status">${line}</p>` : ""}${composer(t)}</footer>`;
}

async function loadChat(id, limit = 200) {
  const data = await api(`/api/live/thread?id=${encodeURIComponent(id)}&limit=${limit}`);
  if (route().id !== id) return;
  state.chat = {
    thread: data.thread,
    items: new Map(data.items.map((i) => [i.id, i])),
    outbox: new Map(data.outbox.map((m) => [m.id, m])),
    fetch: data.fetch,
    more: data.items.length >= limit && limit < 1000,
  };
  if (!state.stream) state.rev = data.rev;
  paint({ bottom: true });
}

function nearBottom() {
  const el = document.scrollingElement;
  return el.scrollHeight - el.scrollTop - el.clientHeight < 160;
}

async function send(form, confirmed = false) {
  const c = state.chat;
  const box = form.elements.text;
  const text = box.value;
  if (!text.trim()) return;
  const days = silentDays(c.thread);
  if (!confirmed && days >= STALE_DAYS) {
    if (!confirm(`Deze chat is ${days} dagen stil. Toch versturen?`)) return;
    confirmed = true;
  }
  const button = form.querySelector("button");
  button.disabled = true;
  try {
    const { message } = await api("/api/live/send", {
      method: "POST",
      body: { thread: c.thread.id, text, confirm_stale: confirmed },
    });
    keepNewer(c.outbox, message);
    // The stream may have repainted while sending: clear the composer that is on screen now.
    for (const el of [box, root.querySelector("textarea[name=text]")]) if (el) el.value = "";
    sessionStorage.removeItem(`draft:${c.thread.id}`);
    paint({ bottom: true });
  } catch (error) {
    if (error.status === 409 && error.body.code === "stale" && !confirmed) {
      if (confirm("Deze chat is al een week of langer stil. Toch versturen?")) return send(form, true);
    } else alert(`Niet verstuurd: ${error.message}`);
  } finally {
    button.disabled = false;
  }
}

// ── settings ───────────────────────────────────────────────────────────
function settingsView(extra = {}) {
  const hosts = state.hosts
    .map((h) => {
      const old = Number(String(h.version || "0").split(".")[0]) < 2;
      return `<li class="host"><span class="dot ${h.online ? "st-running" : "st-unknown"}"></span><div><b>${esc(h.label || h.host)}</b>
        <small>${h.online ? "Online" : `Offline, laatst ${esc(ago(h.seen_at))}`}${old ? " · bridge verouderd: koppel opnieuw om oude chats te openen" : ""}</small></div></li>`;
    })
    .join("");
  const push = extra.push;
  let pushBody = '<p role="status">Laden…</p>';
  if (push && !push.available) pushBody = "<p>Telefoonmeldingen zijn op deze server niet ingesteld.</p>";
  else if (push && !push.eligible) pushBody = "<p>Alleen de eigenaar van de werkruimte krijgt meldingen.</p>";
  else if (push?.subscription)
    pushBody = `<p>Aan. Abonneer in de ntfy-app op onderwerp <code>${esc(push.subscription.topic)}</code> op <code>${esc(push.subscription.server || "")}</code>.</p>
      <p class="buttons"><button type="button" class="btn" data-push-test>Stuur een test</button><button type="button" class="btn" data-push-off>Uitzetten</button></p>`;
  else if (push) pushBody = '<p>Krijg een melding als een agent je iets vraagt of klaar is.</p><button type="button" class="btn primary" data-push-on>Aanzetten</button>';
  return `<header class="bar"><a class="back" href="#/" aria-label="Terug naar chats">‹</a><h1>Instellingen</h1></header>
    <main class="settings">
      <section><h2>Computers</h2>
        ${hosts ? `<ul class="hosts">${hosts}</ul>` : "<p>Nog geen computer gekoppeld.</p>"}
        <form class="addhost" data-addhost><label>Computer toevoegen of opnieuw koppelen<input name="host" placeholder="bijvoorbeeld mac" pattern="[a-z0-9][a-z0-9-]{0,39}" autocapitalize="off" autocomplete="off" required></label><button class="btn">Koppel</button></form>
        ${extra.command ? `<p>Plak dit op <b>${esc(extra.command.host)}</b> in een terminal (werkt één keer, 10 minuten):</p><pre class="cmd">${esc(extra.command.command)}</pre><button type="button" class="btn" data-copy="${esc(extra.command.command)}">Kopieer</button>` : ""}
      </section>
      <section><h2>Weergave</h2>${themeChoice()}</section>
      <section><h2>Meldingen op je telefoon</h2>${pushBody}</section>
      <section><h2>Account</h2><p>${esc(state.me?.email || "")}</p><button type="button" class="btn" data-logout>Uitloggen</button></section>
    </main>`;
}

const THEMES = [["system", "Systeem"], ["light", "Licht"], ["dark", "Donker"]];

function themeChoice() {
  const current = globalThis.commonplaceTheme?.choice() || "system";
  return `<div class="themes" role="group" aria-label="Weergave">${THEMES.map(
    ([value, label]) => `<button type="button" class="btn" data-theme-set="${value}" aria-pressed="${current === value}">${label}</button>`,
  ).join("")}</div><p class="hint">Systeem volgt de instelling van dit apparaat. De keuze geldt alleen op dit apparaat.</p>`;
}

let settingsExtra = {};
async function loadSettings() {
  const [live, push] = await Promise.all([api("/api/live/chats?limit=1"), api("/api/phone-push").catch(() => ({ available: false }))]);
  state.hosts = live.hosts;
  if (!state.stream) state.rev = live.rev;
  settingsExtra = { ...settingsExtra, push };
  if (route().name === "settings") paint();
}

// ── sign-in ────────────────────────────────────────────────────────────
const SIGNIN = {
  expired: "Deze inloglink is verlopen of al gebruikt. Vraag een nieuwe aan.",
  throttled: "Te veel pogingen. Wacht even en probeer het opnieuw.",
};

async function signin() {
  stopStream();
  const code = new URLSearchParams(location.search).get("signin");
  const { providers = [] } = await api("/app/auth/providers").catch(() => ({}));
  root.innerHTML = `<main class="signin">
    <img class="logo" src="/app/icon.svg" alt="">
    <h1>Commonplace</h1><p class="lead">Al je agentchats op één plek.</p>
    ${providers.map((p) => `<a class="btn provider" href="${esc(p.url)}">Doorgaan met ${esc(p.name)}</a>`).join("")}
    <form data-email><label>E-mail<input name="email" type="email" autocomplete="email" required></label><button class="btn primary">Stuur me een inloglink</button></form>
    <p class="signin-msg" role="status">${esc(SIGNIN[code] || "")}</p>
  </main>`;
}

// ── routing, rendering, live updates ───────────────────────────────────
function route() {
  const hash = location.hash.replace(/^#\/?/, "");
  if (hash.startsWith("chat/")) return { name: "chat", id: decodeURIComponent(hash.slice(5)) };
  if (hash === "instellingen") return { name: "settings" };
  return { name: "list" };
}

function paint({ bottom = false } = {}) {
  const r = route();
  const stick = bottom || (r.name === "chat" && nearBottom());
  const active = document.activeElement;
  const draft = root.querySelector("textarea[name=text]")?.value;
  const search = active?.name === "q";
  const typed = search ? active.value : null; // a list update never undoes typing
  root.innerHTML = r.name === "chat" ? chatView() : r.name === "settings" ? settingsView(settingsExtra) : listView();
  const box = root.querySelector("textarea[name=text]");
  if (box && state.chat) {
    box.value = draft ?? sessionStorage.getItem(`draft:${state.chat.thread.id}`) ?? "";
    grow(box);
    if (active?.name === "text") box.focus();
  }
  if (search) {
    const input = root.querySelector("input[name=q]");
    if (input) {
      input.value = typed;
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    }
  }
  if (stick) window.scrollTo(0, document.scrollingElement.scrollHeight);
}

function grow(box) {
  box.style.height = "auto";
  box.style.height = `${Math.min(box.scrollHeight, 200)}px`;
}

function stopStream() {
  state.stream?.close();
  state.stream = null;
  state.streamFor = undefined;
}

function startStream(thread) {
  if (state.stream && state.streamFor === thread) return;
  stopStream();
  const params = new URLSearchParams({ after: String(state.rev) });
  if (thread) params.set("thread", thread);
  const stream = new EventSource(`/api/live/stream?${params}`);
  state.stream = stream;
  state.streamFor = thread;
  stream.addEventListener("changes", (event) => {
    const changes = JSON.parse(event.data);
    state.rev = Math.max(state.rev, changes.rev);
    applyChanges(changes);
  });
  stream.onerror = () => {
    // EventSource reconnects with its last id; a closed stream (signed out) does not.
    if (stream.readyState === EventSource.CLOSED) setTimeout(() => boot(), 3000);
  };
}

function applyChanges(changes) {
  for (const h of changes.hosts) {
    const i = state.hosts.findIndex((x) => x.host === h.host);
    if (i < 0) state.hosts.push(h);
    else state.hosts[i] = h;
  }
  const r = route();
  if (r.name === "chat" && state.chat) {
    const c = state.chat;
    const stick = nearBottom();
    let changed = false;
    for (const t of changes.threads) if (t.id === c.thread.id) {
      c.thread = { ...c.thread, ...t };
      changed = true;
    }
    for (const i of changes.items) if (i.thread === c.thread.id) {
      keepNewer(c.items, i);
      changed = true;
    }
    for (const m of changes.outbox) if (m.thread === c.thread.id) {
      if (m.kind === "fetch") c.fetch = m.state === "delivered" ? (c.items.size ? null : c.fetch) : m;
      else keepNewer(c.outbox, m);
      changed = true;
    }
    if (changed) paint({ bottom: stick });
  } else if (r.name === "list") {
    applyThreads(changes.threads);
    if (changes.hosts.length) paint();
  } else if (changes.hosts.length) paint();
}

async function show() {
  // Read first, then stream from the rev of that read: the stream never replays history.
  const r = route();
  const target = r.name === "chat" ? r.id : null;
  if (state.streamFor !== target) stopStream();
  if (r.name === "chat") {
    if (state.chat?.thread.id !== r.id) state.chat = null;
    paint();
    await loadChat(r.id);
  } else if (r.name === "settings") {
    paint();
    await loadSettings();
  } else {
    state.chat = null;
    paint();
    await loadList({ keep: state.list !== null });
  }
  if (route().name === r.name && (r.name !== "chat" || route().id === r.id)) startStream(target);
}

async function boot() {
  try {
    state.me = await api("/api/me");
  } catch (error) {
    if (error.status === 401) return signin();
    root.innerHTML = `<main class="signin"><p role="status">Commonplace is niet bereikbaar. Controleer je verbinding.</p><button type="button" class="btn" data-retry>Opnieuw</button></main>`;
    return;
  }
  await show().catch(failed);
}

function failed(error) {
  if (error?.status === 401) return signin();
  state.notice = `Er ging iets mis: ${error?.message || error}`;
  paint();
}

// ── events ─────────────────────────────────────────────────────────────
window.addEventListener("hashchange", () => show().catch(failed));

let searchTimer = 0;
root.addEventListener("input", (event) => {
  const el = event.target;
  if (el.name === "q") {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.q = el.value.trim();
      loadList().catch(failed);
    }, 250);
  } else if (el.name === "text") {
    grow(el);
    if (state.chat) sessionStorage.setItem(`draft:${state.chat.thread.id}`, el.value);
  }
});

root.addEventListener("keydown", (event) => {
  if (event.target.name === "text" && event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
    event.preventDefault();
    send(event.target.form);
  }
});

root.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  if (form.matches("[data-send]")) return send(form);
  if (form.matches("[data-search]")) {
    state.q = form.elements.q.value.trim();
    form.elements.q.blur();
    return loadList().catch(failed);
  }
  if (form.matches("[data-email]")) {
    const msg = root.querySelector(".signin-msg");
    msg.textContent = "Bezig met versturen…";
    try {
      await api("/app/auth/email", { method: "POST", body: { email: form.elements.email.value, next: "" } });
      msg.textContent = "Als dit adres kan inloggen, staat er een link in je mail.";
    } catch (error) {
      msg.textContent = error.status === 429 ? SIGNIN.throttled : "Versturen lukte niet. Probeer het opnieuw.";
    }
    return;
  }
  if (form.matches("[data-addhost]")) {
    try {
      const name = form.elements.host.value.trim().toLowerCase();
      settingsExtra.command = await api("/api/live/hosts", { method: "POST", body: { host: name, label: name } });
      paint();
    } catch (error) {
      alert(error.message);
    }
  }
});

root.addEventListener("click", async (event) => {
  const el = event.target.closest("button");
  if (!el) return;
  try {
    if (el.dataset.themeSet) {
      globalThis.commonplaceTheme?.set(el.dataset.themeSet);
      paint();
    } else if (el.dataset.view) {
      state.view = el.dataset.view;
      state.list = null;
      paint();
      await loadList();
    } else if (el.hasAttribute("data-more")) await loadMore();
    else if (el.hasAttribute("data-older")) await loadChat(state.chat.thread.id, 1000);
    else if (el.hasAttribute("data-pin")) {
      const { thread } = await api("/api/live/pin", { method: "POST", body: { thread: state.chat.thread.id, pinned: !state.chat.thread.pinned } });
      state.chat.thread = thread;
      paint();
    } else if (el.dataset.cancel) {
      const { message } = await api("/api/live/cancel", { method: "POST", body: { id: Number(el.dataset.cancel) } });
      keepNewer(state.chat.outbox, message);
      paint();
    } else if (el.hasAttribute("data-t3")) {
      const t = state.chat.thread;
      await navigator.clipboard?.writeText(t.native_id).catch(() => {});
      alert(`Open T3 op ${hostLabel(t.host)} en ga verder met sessie ${t.native_id} (gekopieerd).`);
    } else if (el.dataset.copy) {
      await navigator.clipboard?.writeText(el.dataset.copy);
      el.textContent = "Gekopieerd";
    } else if (el.hasAttribute("data-push-on")) {
      await api("/api/phone-push", { method: "POST" });
      await loadSettings();
    } else if (el.hasAttribute("data-push-off")) {
      await api("/api/phone-push", { method: "DELETE" });
      await loadSettings();
    } else if (el.hasAttribute("data-push-test")) {
      await api("/api/phone-push/test", { method: "POST" });
      el.textContent = "Test verstuurd";
    } else if (el.hasAttribute("data-logout")) {
      await api("/app/logout", { method: "POST" }).catch(() => {});
      state.me = null;
      state.list = null;
      await signin();
    } else if (el.hasAttribute("data-retry")) await boot();
  } catch (error) {
    failed(error);
  }
});

document.addEventListener("visibilitychange", () => {
  // Back from the background: catch up at once instead of waiting for the stream.
  if (document.visibilityState === "visible" && state.me) show().catch(failed);
});

boot();
