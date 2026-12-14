// Live: every agent thread on the owner's machines, updated from one event stream, with a composer into the open thread.
// #/live lists the threads by host; #/live/<id> opens one. The pure helpers below are what the screen draws from.
import { escape as e, elapsed } from './api.js';

export const TITLE = 'Live';
const ACTIVE = new Set(['running', 'waiting', 'error']);
const TONES = new Set(['running', 'waiting', 'error', 'idle', 'settled']);
const STATUS_WORDS = { running: 'Running', waiting: 'Waiting', error: 'Error', idle: 'Idle', settled: 'Settled', unknown: 'Unknown' };
const OUTBOX_WORDS = { queued: 'Queued', sending: 'Sending', delivered: 'Delivered', failed: 'Failed' };
const rows = value => Array.isArray(value) ? value : [];
const stamp = value => Date.parse(value || '') || 0;

/** The thread id named by the address, or ''. */
export function liveId(hash = '') {
  const match = /^#\/live\/([^/?#]+)/.exec(String(hash));
  if (!match) return '';
  try { return decodeURIComponent(match[1]); } catch { return ''; }
}
export const liveHash = id => id ? `#/live/${encodeURIComponent(id)}` : '#/live';

/** The dot class for a status; anything unknown is 'unknown'. */
export const statusTone = status => TONES.has(status) ? status : 'unknown';
export const isActive = thread => ACTIVE.has(thread?.status) || thread?.signal === 'NEEDS-JEFFREY';

/** Merge changed rows into a list by id. A row never replaces a newer one (higher rev). Returns a new array. */
export function upsert(list, changed, key = 'id') {
  const map = new Map(rows(list).map(row => [String(row[key]), row]));
  for (const row of rows(changed)) {
    if (row == null || row[key] == null) continue;
    const id = String(row[key]), old = map.get(id);
    if (old && Number.isFinite(old.rev) && Number.isFinite(row.rev) && row.rev < old.rev) continue;
    map.set(id, old ? { ...old, ...row } : row);
  }
  return [...map.values()];
}

/** Active threads (running, waiting, error) first, then the most recently updated. */
export function sortThreads(threads) {
  const rank = thread => ACTIVE.has(thread.status) ? 0 : 1;
  return [...rows(threads)].sort((a, b) => rank(a) - rank(b) || stamp(b.updated_at) - stamp(a.updated_at) || String(a.id).localeCompare(String(b.id)));
}

const OFFLINE_MS = 90000;
/** A host is online while it published within the last 90 s (the server's own flag can be stale in an open page). */
export function hostOnline(host, now = Date.now()) {
  if (host?.online !== true) return false;
  const seen = Date.parse(host.seen_at || '');
  return Number.isNaN(seen) || now - seen <= OFFLINE_MS;
}

/** Visible threads grouped by host: online hosts first, then by label. Archived threads are hidden.
 * A thread of an offline host cannot be known to run, so it shows as unknown. */
export function groupThreads({ hosts = [], threads = [] } = {}, filter = 'all', now = Date.now()) {
  const known = new Map(rows(hosts).map(host => [String(host.host), host]));
  const groups = new Map();
  for (const thread of sortThreads(threads)) {
    if (thread.archived || (filter === 'active' && !isActive(thread))) continue;
    const id = String(thread.host ?? '');
    if (!groups.has(id)) {
      const host = known.get(id) || { host: id, label: id, online: false };
      groups.set(id, { host: id, label: host.label || host.host || 'Machine', online: hostOnline(host, now), threads: [] });
    }
    const group = groups.get(id);
    group.threads.push(!group.online && ['running', 'waiting'].includes(thread.status) ? { ...thread, status: 'unknown' } : thread);
  }
  return [...groups.values()].sort((a, b) => Number(b.online) - Number(a.online) || a.label.localeCompare(b.label));
}

/** Timeline items for one thread, by ordinal. */
export const sortItems = items => [...rows(items)].sort((a, b) => (a.ordinal ?? 0) - (b.ordinal ?? 0) || String(a.id).localeCompare(String(b.id)));

const SKEW = 120000;
/** Outbox messages not yet shown as a user item: each user item with the same text (at or after the message, give or take
 *  clock skew between machines) accounts for one message, oldest first. */
export function pendingOutbox(outbox, items) {
  const users = sortItems(items).filter(item => item.kind === 'user').map(item => ({ text: String(item.text || '').trim(), at: stamp(item.at), used: false }));
  const pending = [];
  for (const message of [...rows(outbox)].sort((a, b) => stamp(a.at) - stamp(b.at) || String(a.id).localeCompare(String(b.id)))) {
    const text = String(message.text || '').trim(), at = stamp(message.at);
    const match = users.find(user => !user.used && user.text === text && (!at || !user.at || user.at >= at - SKEW));
    if (match) match.used = true;
    else pending.push(message);
  }
  return pending;
}

const when = at => {
  const age = at ? elapsed(at) : '';
  return age && age !== '—' ? `<time datetime="${e(at)}">${e(age)}</time>` : '';
};
const threadName = thread => thread?.title || thread?.project || thread?.native_id || 'Thread';
const firstLine = text => String(text || '').split('\n').find(line => line.trim()) || '';

export function rowHTML(thread, selected = '') {
  const tone = statusTone(thread.status), needs = thread.signal === 'NEEDS-JEFFREY';
  return `<a class="lv-row${tone === 'settled' ? ' dim' : ''}" href="${liveHash(thread.id)}" data-thread="${e(thread.id)}"${String(thread.id) === String(selected) ? ' aria-current="page"' : ''}>`
    + `<i class="lv-dot ${tone}" role="img" aria-label="${STATUS_WORDS[tone]}"></i>`
    + `<span class="lv-row-main"><span class="lv-row-top"><b class="lv-title">${e(threadName(thread))}</b>${needs ? `<span class="lv-flag" title="${e(thread.signal_text || '')}">Needs you</span>` : ''}${when(thread.updated_at)}</span>`
    + `<span class="lv-row-sub">${thread.project && thread.title ? `<span class="lv-proj">${e(thread.project)}</span>` : ''}<span class="lv-last">${e(firstLine(thread.last_text))}</span></span></span></a>`;
}

/** The Add host strip: a host-name form, then the one-time install command. */
export function addHTML(add) {
  if (!add) return '';
  if (add.command) return `<div class="lv-add"><code class="lv-cmd">${e(add.command)}</code><button type="button" data-lv="copy">${add.copied ? 'Copied' : 'Copy'}</button></div>`;
  return `<form class="lv-add" data-lv-form="add"><input name="host" required maxlength="40" pattern="[a-z0-9][a-z0-9-]*" placeholder="Host name" aria-label="Host name" value="${e(add.host || '')}"><button type="submit"${add.busy ? ' disabled' : ''}>Add</button>${add.error ? `<p class="lv-err" role="alert">${e(add.error)}</p>` : ''}</form>`;
}

export function listHTML({ hosts = [], threads = [], filter = 'all', selected = '', state = 'ready', add = null } = {}) {
  const seg = ['active', 'all'].map(id => `<button type="button" data-lv="filter" data-filter="${id}" aria-pressed="${filter === id}">${id === 'active' ? 'Active' : 'All'}</button>`).join('');
  const bar = `<header class="lv-bar"><button type="button" class="lv-plus" data-lv="add" aria-label="Add host" aria-expanded="${add ? 'true' : 'false'}">+</button><div class="lv-seg" role="group" aria-label="Filter">${seg}</div></header>${addHTML(add)}`;
  if (state === 'forbidden') return `<p class="lv-note">Owner only</p>`;
  if (state === 'error') return `${bar}<p class="lv-note" role="alert">Could not load. <button type="button" class="lv-link" data-lv="retry">Retry</button></p>`;
  if (state === 'loading') return `${bar}<p class="lv-note" role="status">Loading…</p>`;
  const groups = groupThreads({ hosts, threads }, filter);
  if (!groups.length) return `${bar}<p class="lv-note">${rows(threads).some(thread => !thread.archived) ? 'Nothing active' : 'No agents connected'}</p>`;
  return `${bar}<div class="lv-groups">${groups.map(group => `<section class="lv-group${group.online ? '' : ' offline'}"><h2 class="lv-host"><i class="lv-dot ${group.online ? 'running still' : 'idle'}" role="img" aria-label="${group.online ? 'Online' : 'Offline'}"></i>${e(group.label)}</h2>${group.threads.map(thread => rowHTML(thread, selected)).join('')}</section>`).join('')}</div>`;
}

export function headHTML(thread) {
  if (!thread) return '<a class="lv-back" href="#/live" aria-label="Back">‹</a>';
  const tone = statusTone(thread.status), model = [thread.provider, thread.model].filter(Boolean).join(' / ');
  return `<a class="lv-back" href="#/live" aria-label="Back">‹</a><div class="lv-head-main"><b class="lv-head-title">${e(threadName(thread))}</b><span class="lv-head-meta"><i class="lv-dot ${tone}"></i>${e(STATUS_WORDS[tone])}${model ? `<span class="lv-model">${e(model)}</span>` : ''}</span></div>`;
}

const STATE_ICON = { running: '<i class="lv-spin" aria-label="Running"></i>', completed: '<span class="lv-ok" aria-label="Done">✓</span>', failed: '<span class="lv-bad" aria-label="Failed">✕</span>' };
/** One timeline item. `open` holds the ids of expanded reasoning and tool rows. */
export function itemHTML(item, open = new Set()) {
  const text = String(item.text || ''), isOpen = open.has(String(item.id)) ? ' open' : '', id = e(item.id);
  const running = item.state === 'running' ? ' running' : '';
  switch (item.kind) {
    case 'user': return `<div class="lv-msg lv-user"><div class="lv-bubble">${e(text)}</div></div>`;
    case 'assistant': return `<div class="lv-msg lv-asst${running}"><div class="lv-text">${e(text)}</div></div>`;
    case 'plan': return `<div class="lv-msg lv-plan${running}">${item.title ? `<b>${e(item.title)}</b>` : ''}<div class="lv-text">${e(text)}</div></div>`;
    case 'reasoning': return `<details class="lv-think" data-open="${id}"${isOpen}><summary>Thinking${running ? ' <i class="lv-spin"></i>' : ''}</summary><div class="lv-text">${e(text)}</div></details>`;
    case 'tool': {
      const label = item.title || firstLine(text) || 'Tool', icon = STATE_ICON[item.state] || '';
      const more = text.trim() && text.trim() !== label.trim();
      const line = `<span class="lv-tool-state">${icon}</span><code>${e(label)}</code>`;
      return more ? `<details class="lv-tool${item.state === 'failed' ? ' failed' : ''}" data-open="${id}"${isOpen}><summary>${line}</summary><pre>${e(text)}</pre></details>` : `<div class="lv-tool${item.state === 'failed' ? ' failed' : ''}"><div class="lv-tool-line">${line}</div></div>`;
    }
    default: return `<p class="lv-status">${e(item.title || firstLine(text))}</p>`;
  }
}
export const pendingHTML = message => `<div class="lv-msg lv-user pending ${e(message.state || 'queued')}"><div class="lv-bubble">${e(message.text)}</div><span class="lv-out-state"${message.detail ? ` title="${e(message.detail)}"` : ''}>${e(OUTBOX_WORDS[message.state] || message.state || 'Queued')}</span></div>`;

function styles(doc) {
  if (globalThis.commonplaceAssetManifest?.styles?.includes('deck-live.css')) return;
  if (!doc?.head || doc.querySelector('link[data-live-style]')) return;
  const link = doc.createElement('link');
  link.rel = 'stylesheet'; link.href = new URL('./deck-live.css', import.meta.url).href;
  link.setAttribute('data-live-style', ''); doc.head.append(link);
}

// The last list, kept across mounts: opening a thread changes the route and remounts the screen, and the list should not blink.
let lastList = null;
const SHELL = '<div class="lv"><aside class="lv-list"></aside><section class="lv-thread"><header class="lv-head"></header><div class="lv-log" role="log" aria-live="polite" aria-relevant="additions"></div><form class="lv-compose" hidden><textarea name="text" rows="1" aria-label="Message"></textarea><button type="submit" class="lv-send">Send</button><p class="lv-err" role="alert" hidden></p></form></section></div>';

/** Mount the screen. One EventSource at a time: the list stream, or the stream of the open thread (which also carries the list). */
export function mount(context) {
  const { root, api } = context, doc = root.ownerDocument || globalThis.document;
  const Source = context.EventSource || globalThis.EventSource;
  styles(doc);
  const view = { rev: 0, hosts: lastList?.hosts || [], threads: lastList?.threads || [], state: lastList ? 'ready' : 'loading', filter: 'all', add: null, selected: liveId(context.route), thread: null, items: [], outbox: [], open: new Set(), posting: false };
  let stopped = false, epoch = 0, source = null, retry = null, ticker = null, drawnList = '', drawnHead = '';
  const cells = new Map();
  root.classList.add('deck-live');
  const headers = ['.head'].map(selector => root.parentElement?.querySelector(selector)).filter(Boolean).map(node => ({ node, hidden: node.hidden }));
  for (const { node } of headers) node.hidden = true;
  root.innerHTML = SHELL;
  const $ = selector => root.querySelector(selector);

  const current = () => view.threads.find(thread => String(thread.id) === String(view.selected)) || view.thread;
  function paintList() {
    const list = $('.lv-list');
    if (!list) return;
    const html = listHTML(view);
    if (html === drawnList) return;
    const scroller = list.querySelector('.lv-groups'), top = scroller?.scrollTop || 0;
    list.innerHTML = drawnList = html;
    const next = list.querySelector('.lv-groups');
    if (next) next.scrollTop = top;
  }
  function paintThread({ jump = false } = {}) {
    const box = $('.lv'), log = $('.lv-log'), head = $('.lv-head'), form = $('.lv-compose');
    box?.setAttribute('data-sel', view.selected ? '1' : '0');
    if (!log || !head) return;
    const thread = view.selected ? current() : null;
    const headHtml = view.selected ? headHTML(thread) : '';
    if (headHtml !== drawnHead) head.innerHTML = drawnHead = headHtml;
    if (form) form.hidden = !(thread && thread.can_send);
    const atBottom = jump || log.scrollHeight - log.scrollTop - log.clientHeight < 48;
    // Keyed cells: an item whose markup did not change keeps its node (and any text selection in it).
    const wanted = view.selected ? [
      ...sortItems(view.items).map(item => [`i:${item.id}`, itemHTML(item, view.open)]),
      ...pendingOutbox(view.outbox, view.items).map(message => [`o:${message.id}`, pendingHTML(message)]),
    ] : [];
    const keep = new Set(wanted.map(([key]) => key));
    for (const [key, cell] of cells) if (!keep.has(key)) { cell.node.remove?.(); cells.delete(key); }
    let previous = null;
    for (const [key, html] of wanted) {
      let cell = cells.get(key);
      if (!cell) {
        const node = doc.createElement('div');
        node.className = 'lv-cell';
        cell = { node, html: null };
        cells.set(key, cell);
      }
      if (cell.html !== html) { cell.node.innerHTML = html; cell.html = html; }
      const after = previous ? previous.nextSibling : log.firstChild;
      if (after !== cell.node) log.insertBefore(cell.node, after);
      previous = cell.node;
    }
    if (atBottom) log.scrollTop = log.scrollHeight;
  }
  const paint = options => { if (!stopped) { paintList(); paintThread(options); } };

  function apply(data) {
    if (!data || typeof data !== 'object') return;
    if (Number.isFinite(data.rev)) view.rev = Math.max(view.rev, data.rev);
    if (data.hosts) view.hosts = upsert(view.hosts, data.hosts, 'host');
    if (data.threads) view.threads = upsert(view.threads, data.threads);
    const mine = row => String(row.thread) === String(view.selected);
    if (view.selected && data.items) view.items = upsert(view.items, rows(data.items).filter(mine));
    if (view.selected && data.outbox) view.outbox = upsert(view.outbox, rows(data.outbox).filter(mine));
    if (data.thread && String(data.thread.id) === String(view.selected)) view.thread = data.thread;
    lastList = { hosts: view.hosts, threads: view.threads };
  }

  function listen() {
    source?.close(); source = null; clearTimeout(retry);
    if (stopped || typeof Source !== 'function') return;
    const url = `/api/live/stream?after=${encodeURIComponent(view.rev)}${view.selected ? `&thread=${encodeURIComponent(view.selected)}` : ''}`;
    const stream = source = new Source(url);
    stream.addEventListener('changes', event => {
      if (stopped || stream !== source) return;
      try { apply(JSON.parse(event.data)); } catch { return; }
      if (view.state !== 'forbidden') view.state = 'ready';
      paint();
    });
    // EventSource reconnects by itself; once it gives up (CLOSED) start a new one from the last rev.
    stream.addEventListener('error', () => {
      if (stopped || stream !== source || stream.readyState !== 2) return;
      retry = setTimeout(listen, 5000);
    });
  }

  async function load() {
    const mine = ++epoch;
    source?.close(); source = null;
    try {
      const [list, detail] = await Promise.all([
        api('/api/live'),
        view.selected ? api(`/api/live/thread?id=${encodeURIComponent(view.selected)}&limit=200`) : null,
      ]);
      if (stopped || mine !== epoch) return;
      view.hosts = rows(list?.hosts); view.threads = rows(list?.threads); view.state = 'ready';
      view.rev = Math.min(...[list?.rev, detail?.rev].filter(Number.isFinite), Infinity);
      if (!Number.isFinite(view.rev)) view.rev = 0;
      lastList = { hosts: view.hosts, threads: view.threads };
      if (detail) { view.thread = detail.thread || null; view.items = rows(detail.items); view.outbox = rows(detail.outbox); }
      paint({ jump: true });
      listen();
    } catch (failure) {
      if (stopped || mine !== epoch) return;
      view.state = failure?.status === 403 ? 'forbidden' : 'error';
      paint();
    }
  }

  function select(id) {
    if (id === view.selected) return;
    Object.assign(view, { selected: id, thread: null, items: [], outbox: [], open: new Set() });
    for (const cell of cells.values()) cell.node.remove?.();
    cells.clear();
    const err = $('.lv-err');
    if (err) err.hidden = true;
    paint({ jump: true });
    void load();
  }

  async function send() {
    const area = $('.lv-compose textarea'), button = $('.lv-send'), err = $('.lv-err');
    const text = area?.value?.trim() || '', thread = view.selected;
    if (!text || view.posting || !thread) return;
    view.posting = true;
    if (area) area.disabled = true;
    if (button) button.disabled = true;
    if (err) err.hidden = true;
    try {
      const answer = await api('/api/live/send', { method: 'POST', body: { thread, text } });
      if (stopped) return;
      if (area && thread === view.selected) area.value = '';
      if (answer?.message && thread === view.selected) { view.outbox = upsert(view.outbox, [{ thread, text, ...answer.message }]); paint({ jump: true }); }
    } catch (failure) {
      if (stopped) return;
      if (err) { err.textContent = failure?.payload?.error || failure?.message || 'Not sent'; err.hidden = false; }
    } finally {
      view.posting = false;
      if (area) { area.disabled = false; if (!stopped) area.focus?.(); }
      if (button) button.disabled = false;
    }
  }

  const onClick = event => {
    const target = event.target?.closest?.('[data-lv]');
    if (!target) return;
    if (target.dataset.lv === 'filter') { view.filter = target.dataset.filter === 'active' ? 'active' : 'all'; paint(); }
    if (target.dataset.lv === 'retry') { view.state = 'loading'; paint(); void load(); }
    if (target.dataset.lv === 'add') { view.add = view.add ? null : {}; paint(); root.querySelector('.lv-add input')?.focus?.(); }
    if (target.dataset.lv === 'copy' && view.add?.command) {
      void globalThis.navigator?.clipboard?.writeText(view.add.command).then(() => { view.add = { ...view.add, copied: true }; paint(); }, () => {});
    }
  };
  async function addHost(form) {
    const host = String(form.elements?.host?.value || '').trim().toLowerCase();
    view.add = { host, busy: true }; paint();
    try {
      const answer = await api('/api/live/hosts', { method: 'POST', body: { host } });
      view.add = { command: answer.command };
    } catch (error) {
      view.add = { host, error: error?.message || 'Could not add' };
    }
    paint();
  }
  const onToggle = event => {
    const id = event.target?.dataset?.open;
    if (!id) return;
    if (event.target.open) view.open.add(id); else view.open.delete(id);
    // Keep the cached markup in step so the next repaint does not fold it again.
    for (const [key, cell] of cells) if (key === `i:${id}`) { const item = view.items.find(row => String(row.id) === id); if (item) cell.html = itemHTML(item, view.open); }
  };
  const onSubmit = event => {
    if (event.target?.dataset?.lvForm === 'add') { event.preventDefault(); void addHost(event.target); return; }
    if (event.target?.classList?.contains('lv-compose')) { event.preventDefault(); void send(); }
  };
  const onKey = event => {
    if (event.target?.name !== 'text' || !event.target.closest?.('.lv-compose')) return;
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); void send(); }
  };
  root.addEventListener('click', onClick);
  root.addEventListener('toggle', onToggle, true);
  root.addEventListener('submit', onSubmit);
  root.addEventListener('keydown', onKey);
  ticker = setInterval(() => paintList(), 30000);
  paint({ jump: true });
  void load();
  return {
    refresh(next) {
      const id = next?.route ? liveId(next.route) : view.selected;
      if (id !== view.selected) select(id);
    },
    stop() {
      stopped = true; epoch++;
      source?.close(); source = null; clearTimeout(retry); clearInterval(ticker);
      root.removeEventListener('click', onClick);
      root.removeEventListener('toggle', onToggle, true);
      root.removeEventListener('submit', onSubmit);
      root.removeEventListener('keydown', onKey);
      cells.clear();
      root.classList.remove('deck-live'); root.innerHTML = '';
      for (const { node, hidden } of headers) node.hidden = hidden;
    },
  };
}
