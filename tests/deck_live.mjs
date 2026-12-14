// Live: the route, upsert by id and rev, thread order and host groups, pending outbox, item markup (escaped), and the mount contract.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { TITLE, groupThreads, headHTML, isActive, itemHTML, listHTML, liveHash, liveId, mount, pendingHTML, pendingOutbox, rowHTML, sortItems, sortThreads, statusTone, upsert } from '../commonplace/web/static/deck-live.js';
import { SCREENS, deckSection } from '../commonplace/web/static/deck.js';
import { SECTIONS, renderShellBar, renderShellMore } from '../commonplace/web/static/deck-shell.js';

const thread = (id, patch = {}) => ({ id, host: 'mac', title: `T ${id}`, project: 'app', status: 'idle', signal: '', updated_at: '2026-12-14T10:00:00Z', archived: false, rev: 1, ...patch });

test('Live registers as a Deck screen, a sidebar place and the #/live address', async () => {
  assert.equal(TITLE, 'Live');
  assert.equal((await SCREENS.live()).TITLE, 'Live');
  assert.deepEqual(SECTIONS.map(([id]) => id).slice(0, 3), ['home', 'work', 'live']);
  for (const hash of ['#/live', '#/live/abc']) assert.equal(deckSection(hash), 'live', hash);
  assert.equal(liveId('#/live'), '');
  assert.equal(liveId(liveHash('codex:a/b c')), 'codex:a/b c');
  assert.equal(liveHash('a/b'), '#/live/a%2Fb');
  assert.equal(liveId('#/live/%E0%A4%A'), '', 'a broken escape opens no thread');
  const bar = renderShellBar({ hash: '#/live/x', sections: SECTIONS, section: 'live', bots: [], directory: {} });
  assert.match(bar, /<a class="nav" href="#\/live" aria-current="page">[^]*?Live<\/span><\/a>/);
  assert.match(renderShellMore({ sections: SECTIONS, section: 'live' }), /<a href="#\/live" aria-current="page">Live<\/a>/, 'the phone reaches Live from the More sheet');
});

test('status tones and the active rule', () => {
  for (const status of ['running', 'waiting', 'error', 'idle', 'settled']) assert.equal(statusTone(status), status);
  assert.equal(statusTone('nonsense'), 'unknown');
  assert.equal(statusTone(undefined), 'unknown');
  assert.ok(isActive(thread(1, { status: 'running' })) && isActive(thread(2, { status: 'error' })));
  assert.ok(isActive(thread(3, { signal: 'NEEDS-JEFFREY' })), 'a thread that needs the owner counts as active');
  assert.ok(!isActive(thread(4, { status: 'settled' })));
});

test('upsert merges by id, keeps order of first sight, and never lets an older rev win', () => {
  const list = [{ id: 'a', text: 'x', rev: 3 }, { id: 'b', text: 'y', rev: 1 }];
  const next = upsert(list, [{ id: 'b', text: 'y2', rev: 2 }, { id: 'a', text: 'old', rev: 2 }, { id: 'c', text: 'z', rev: 4 }, null, { text: 'no id' }]);
  assert.deepEqual(next, [{ id: 'a', text: 'x', rev: 3 }, { id: 'b', text: 'y2', rev: 2 }, { id: 'c', text: 'z', rev: 4 }]);
  assert.equal(list[1].text, 'y', 'the input is not mutated');
  assert.deepEqual(upsert([{ host: 'h', online: false }], [{ host: 'h', online: true }], 'host'), [{ host: 'h', online: true }]);
  assert.deepEqual(upsert(null, [{ id: 1 }]), [{ id: 1 }]);
});

test('threads: running, waiting and error first, then newest; archived hidden; grouped by host, online hosts first', () => {
  const threads = [
    thread('old-idle', { updated_at: '2026-12-14T09:00:00Z' }),
    thread('new-idle', { updated_at: '2026-12-14T11:00:00Z' }),
    thread('run', { status: 'running', updated_at: '2026-12-14T08:00:00Z' }),
    thread('wait', { status: 'waiting', updated_at: '2026-12-14T08:30:00Z' }),
    thread('gone', { archived: true, status: 'running' }),
    thread('pc', { host: 'pc', status: 'error' }),
    thread('stray', { host: 'nowhere', status: 'settled' }),
  ];
  assert.deepEqual(sortThreads(threads).filter(t => t.host === 'mac' && !t.archived).map(t => t.id), ['wait', 'run', 'new-idle', 'old-idle']);
  const hosts = [{ host: 'pc', label: 'Windows PC', online: false }, { host: 'mac', label: 'MacBook', online: true }];
  const groups = groupThreads({ hosts, threads });
  assert.deepEqual(groups.map(g => [g.label, g.online, g.threads.map(t => t.id)]), [['MacBook', true, ['wait', 'run', 'new-idle', 'old-idle']], ['nowhere', false, ['stray']], ['Windows PC', false, ['pc']]]);
  assert.deepEqual(groupThreads({ hosts, threads }, 'active').flatMap(g => g.threads.map(t => t.id)), ['wait', 'run', 'pc']);
});

test('items sort by ordinal; an outbox message disappears once a matching user item shows up', () => {
  assert.deepEqual(sortItems([{ id: 'b', ordinal: 2 }, { id: 'a', ordinal: 1 }, { id: 'c', ordinal: 2 }]).map(i => i.id), ['a', 'b', 'c']);
  const outbox = [
    { id: 1, text: 'hi', state: 'delivered', at: '2026-12-14T10:00:00Z' },
    { id: 2, text: 'hi', state: 'sending', at: '2026-12-14T10:01:00Z' },
    { id: 3, text: 'other', state: 'failed', at: '2026-12-14T10:02:00Z' },
    { id: 4, text: 'early', state: 'queued', at: '2026-12-14T10:30:00Z' },
  ];
  const items = [
    { id: 'u1', kind: 'user', text: ' hi \n', ordinal: 5, at: '2026-12-14T10:00:05Z' },
    { id: 'a1', kind: 'assistant', text: 'hi', ordinal: 6, at: '2026-12-14T10:00:06Z' },
    { id: 'u0', kind: 'user', text: 'early', ordinal: 1, at: '2026-12-14T09:00:00Z' },
  ];
  assert.deepEqual(pendingOutbox(outbox, items).map(m => m.id), [2, 3, 4], 'one user item accounts for one message; an older identical message does not count');
  assert.deepEqual(pendingOutbox(outbox, []).map(m => m.id), [1, 2, 3, 4]);
  assert.deepEqual(pendingOutbox(null, null), []);
});

test('timeline markup: bubbles, collapsed thinking, tool rows, pending state; text is always escaped', () => {
  const evil = '<img src=x onerror=alert(1)>\nline 2';
  const user = itemHTML({ id: 'u', kind: 'user', text: evil });
  assert.match(user, /class="lv-msg lv-user"/);
  assert.ok(user.includes('&lt;img src=x onerror=alert(1)&gt;\nline 2') && !user.includes('<img'));
  assert.match(itemHTML({ id: 'a', kind: 'assistant', text: 'ok', state: 'running' }), /lv-asst running/);
  const think = itemHTML({ id: 'r', kind: 'reasoning', text: 'hmm' });
  assert.match(think, /<details class="lv-think" data-open="r"><summary>Thinking<\/summary>/);
  assert.match(itemHTML({ id: 'r', kind: 'reasoning', text: 'hmm' }, new Set(['r'])), /data-open="r" open>/);
  const tool = itemHTML({ id: 't', kind: 'tool', title: 'Bash: ls', text: 'Bash: ls\nfile.txt', state: 'completed' });
  assert.match(tool, /<details class="lv-tool" data-open="t"><summary><span class="lv-tool-state"><span class="lv-ok"[^>]*>✓<\/span><\/span><code>Bash: ls<\/code><\/summary><pre>Bash: ls\nfile.txt<\/pre>/);
  assert.match(itemHTML({ id: 't2', kind: 'tool', text: 'grep x', state: 'failed' }), /<div class="lv-tool failed"><div class="lv-tool-line">[^]*<code>grep x<\/code>/, 'nothing more to show: no expander');
  assert.match(itemHTML({ id: 's', kind: 'status', text: 'Compacted' }), /<p class="lv-status">Compacted<\/p>/);
  assert.match(pendingHTML({ id: 1, text: '<b>', state: 'failed', detail: 'offline' }), /pending failed[^]*&lt;b&gt;[^]*title="offline">Failed</);
});

test('list and header markup: dots, Needs you badge, filter, empty and owner-only lines', () => {
  const row = rowHTML(thread('x/1', { status: 'running', signal: 'NEEDS-JEFFREY', last_text: 'first\nsecond', title: '<T>' }), 'x/1');
  assert.match(row, /href="#\/live\/x%2F1" data-thread="x\/1" aria-current="page"><i class="lv-dot running"/);
  assert.match(row, /<b class="lv-title">&lt;T&gt;<\/b><span class="lv-flag"[^>]*>Needs you<\/span>/);
  assert.match(row, /<span class="lv-last">first<\/span>/);
  assert.match(rowHTML(thread('s', { status: 'settled' })), /class="lv-row dim"/);
  assert.match(listHTML({ hosts: [], threads: [] }), /<p class="lv-note">No agents connected<\/p>/);
  assert.match(listHTML({ threads: [thread('i')], filter: 'active' }), /Nothing active/);
  assert.match(listHTML({ threads: [thread('i')], filter: 'active' }), /data-filter="active" aria-pressed="true"/);
  assert.equal(listHTML({ state: 'forbidden' }).replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim(), 'Owner only');
  assert.match(headHTML(thread('h', { status: 'waiting', provider: 'codex', model: 'gpt' })), /lv-dot waiting[^]*Waiting<span class="lv-model">codex \/ gpt<\/span>/);
});

// ---- mount, with a tiny DOM: enough for querySelector on the fixed shell, cells and the log. ----
function fakeDom() {
  const nodes = new Map();
  const el = (cls) => ({ className: cls, innerHTML: '', hidden: false, attrs: {}, children: [], scrollTop: 0, scrollHeight: 0, clientHeight: 0,
    setAttribute(k, v) { this.attrs[k] = v; }, querySelector: () => null, remove() { for (const n of nodes.values()) n.children = n.children.filter(c => c !== this); },
    get firstChild() { return this.children[0] || null; },
    insertBefore(node, ref) { this.children = this.children.filter(c => c !== node); const at = ref ? this.children.indexOf(ref) : -1; if (at < 0) this.children.push(node); else this.children.splice(at, 0, node); node.parent = this; },
    get nextSibling() { const list = this.parent?.children || []; return list[list.indexOf(this) + 1] || null; } });
  for (const cls of ['.lv', '.lv-list', '.lv-head', '.lv-log', '.lv-compose', '.lv-err', '.lv-compose textarea', '.lv-send']) nodes.set(cls, el(cls));
  nodes.get('.lv-compose').hidden = true;
  const listeners = {}, classes = new Set();
  const root = { parentElement: null, classes, listeners, innerHTML: '', ownerDocument: { head: null, createElement: () => el('cell'), querySelector: () => null },
    classList: { add: n => classes.add(n), remove: n => classes.delete(n) },
    addEventListener: (t, fn) => { listeners[t] = fn; }, removeEventListener: t => { delete listeners[t]; },
    querySelector: sel => nodes.get(sel) || null };
  return { root, nodes };
}
class FakeSource {
  static all = [];
  constructor(url) { this.url = url; this.on = {}; this.closed = false; this.readyState = 1; FakeSource.all.push(this); }
  addEventListener(type, fn) { this.on[type] = fn; }
  close() { this.closed = true; this.readyState = 2; }
  emit(data) { this.on.changes?.({ data: JSON.stringify(data) }); }
}
const settle = () => new Promise(resolve => setTimeout(resolve, 5));

test('mount: list, stream with the open thread, live upserts, send, and stop closes the stream', async () => {
  FakeSource.all = [];
  const { root, nodes } = fakeDom(), calls = [];
  const api = async (path, options) => {
    calls.push([path, options?.body]);
    if (path === '/api/live') return { rev: 10, hosts: [{ host: 'mac', label: 'Mac', online: true }], threads: [thread('t1', { can_send: true, status: 'running' })] };
    if (path.startsWith('/api/live/thread')) return { rev: 9, thread: thread('t1', { can_send: true }), items: [{ id: 'i1', thread: 't1', kind: 'assistant', text: 'hello', ordinal: 1, rev: 9 }], outbox: [] };
    if (path === '/api/live/send') return { message: { id: 'm1', state: 'queued', at: '2026-12-14T10:00:00Z' } };
    throw new Error(path);
  };
  const ui = mount({ root, api, route: '#/live/t1', EventSource: FakeSource });
  assert.ok(root.classes.has('deck-live'));
  await settle();
  assert.deepEqual(calls.map(c => c[0]), ['/api/live', '/api/live/thread?id=t1&limit=200']);
  assert.equal(FakeSource.all.length, 1);
  assert.equal(FakeSource.all[0].url, '/api/live/stream?after=9&thread=t1', 'one stream from the older rev, scoped to the open thread');
  assert.match(nodes.get('.lv-list').innerHTML, /Mac[^]*T t1/);
  assert.equal(nodes.get('.lv-compose').hidden, false, 'the composer shows for a thread that takes messages');
  const log = nodes.get('.lv-log');
  assert.equal(log.children.length, 1);
  assert.match(log.children[0].innerHTML, /hello/);
  const first = log.children[0];
  FakeSource.all[0].emit({ rev: 11, threads: [thread('t1', { title: 'Renamed', can_send: true, rev: 11 })], items: [{ id: 'i1', thread: 't1', kind: 'assistant', text: 'hello world', ordinal: 1, rev: 11 }, { id: 'i0', thread: 't1', kind: 'user', text: 'hi', ordinal: 0, rev: 11 }, { id: 'x', thread: 'other', kind: 'user', text: 'nope', ordinal: 2 }], outbox: [] });
  assert.equal(log.children.length, 2);
  assert.match(log.children[0].innerHTML, /lv-user/, 'items re-sort by ordinal');
  assert.equal(log.children[1], first, 'an updated item keeps its node');
  assert.match(first.innerHTML, /hello world/);
  assert.match(nodes.get('.lv-list').innerHTML, /Renamed/);
  nodes.get('.lv-compose textarea').value = ' ship it ';
  root.listeners.submit({ target: { classList: { contains: c => c === 'lv-compose' } }, preventDefault() {} });
  await settle();
  assert.deepEqual(calls.at(-1), ['/api/live/send', { thread: 't1', text: 'ship it' }]);
  assert.equal(nodes.get('.lv-compose textarea').value, '');
  assert.match(log.children.at(-1).innerHTML, /pending queued[^]*ship it/);
  FakeSource.all[0].emit({ rev: 12, items: [{ id: 'u9', thread: 't1', kind: 'user', text: 'ship it', ordinal: 3, at: '2026-12-14T10:00:02Z' }], outbox: [{ id: 'm1', thread: 't1', text: 'ship it', state: 'delivered', at: '2026-12-14T10:00:00Z', rev: 12 }] });
  assert.ok(!log.children.some(c => /pending/.test(c.innerHTML)), 'the delivered message is now a user item, not a pending bubble');
  ui.stop();
  assert.ok(FakeSource.all[0].closed);
  assert.equal(root.classes.has('deck-live'), false);
  assert.equal(root.listeners.click, undefined);
});

test('mount: a 403 says Owner only and opens no stream', async () => {
  FakeSource.all = [];
  const { root, nodes } = fakeDom();
  const ui = mount({ root, api: async () => { throw Object.assign(new Error('no'), { status: 403 }); }, route: '#/live', EventSource: FakeSource });
  await settle();
  assert.match(nodes.get('.lv-list').innerHTML, /Owner only/);
  assert.equal(FakeSource.all.length, 0);
  ui.stop();
});

test('mount: a send the server refuses shows its error inline and keeps the text', async () => {
  FakeSource.all = [];
  const { root, nodes } = fakeDom();
  const api = async (path) => {
    if (path === '/api/live') return { rev: 1, hosts: [], threads: [thread('t', { can_send: true })] };
    if (path.startsWith('/api/live/thread')) return { rev: 1, thread: thread('t', { can_send: true }), items: [], outbox: [] };
    throw Object.assign(new Error('Request failed (400)'), { status: 400, payload: { error: 'This thread is read-only' } });
  };
  const ui = mount({ root, api, route: '#/live/t', EventSource: FakeSource });
  await settle();
  nodes.get('.lv-compose textarea').value = 'hello';
  root.listeners.keydown({ target: { name: 'text', closest: () => ({}) }, key: 'Enter', shiftKey: false, preventDefault() {} });
  await settle();
  assert.equal(nodes.get('.lv-err').hidden, false);
  assert.equal(nodes.get('.lv-err').textContent, 'This thread is read-only');
  assert.equal(nodes.get('.lv-compose textarea').value, 'hello');
  ui.stop();
});
