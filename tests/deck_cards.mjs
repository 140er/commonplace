// Deck cards: the shared card, strip, stack, summary and progress pieces, and where each screen uses them.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import { cardHTML, stripHTML, stackHTML, summaryHTML, progressHTML, fieldHTML, startFields, duration, clock, VISIBLE_STRIPS } from '../commonplace/web/static/deck-cards.js';
import { deckHTML, stepLog, prHTML } from '../commonplace/web/static/deck-pipeline.js';
import { cardRunsHTML, isLive } from '../commonplace/web/static/cardruns.js';
import { boardView } from '../commonplace/web/static/board.js';
import { renderDetails } from '../commonplace/web/static/details.js';

const read = name => readFileSync(new URL(`../commonplace/web/static/${name}`, import.meta.url), 'utf8');
const css = read('deck-cards.css');
const fixture = JSON.parse(readFileSync(new URL('./pipeline_fixture.json', import.meta.url), 'utf8'));
const pr = number => structuredClone(fixture.prs.find(row => row.pr === number));
const text = html => html.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim();

test('a card shows its mark, title, time, progress field and one log line, all escaped', () => {
  const html = cardHTML({ state: 'running', phase: 'pink', title: 'Check <b>', time: '1m 04s', live: 64, stamp: '11:34:27', log: 'Running "tests" & more' });
  assert.match(html, /<article class="dk-card" data-state="running" data-phase="pink"/);
  assert.match(html, /<h4>Check &lt;b&gt;<\/h4>/);
  assert.match(html, /data-dk-live="64">1m 04s</);
  assert.match(html, /<div class="dk-field" data-phase="pink" data-state="running" data-live="true"/);
  assert.match(html, /<p class="dk-log"><time>11:34:27<\/time> <span>Running &quot;tests&quot; &amp; more<\/span><\/p>/);
  assert.equal((html.match(/class="dk-log"/g) || []).length, 1);
  assert.doesNotMatch(html, /<b>/);
});

test('a finished field is drawn still, and a stated progress is clamped', () => {
  assert.match(fieldHTML({ phase: 'green', state: 'pass' }), /data-live="false"/);
  assert.match(fieldHTML({ progress: 7 }), /data-progress="1.000"/);
  assert.match(fieldHTML({ progress: -2 }), /data-progress="0.000"/);
  assert.match(progressHTML({ phase: 'blue', label: 'Building' }), /role="img" aria-label="Building"[^>]*><div class="dk-field dk-field-slim"/);
});

test('the stack shows the nearest three strips and fades the older ones', () => {
  const strips = ['a', 'b', 'c', 'd', 'e'].map(title => stripHTML({ title, time: '1s' }));
  const html = stackHTML({ strips, front: '<article>front</article>', label: 'Steps' });
  const layers = [...html.matchAll(/<div class="dk-layer" data-depth="(\d)"( data-fade="out" aria-hidden="true")?>/g)].map(m => [m[1], !!m[2]]);
  assert.deepEqual(layers, [['4', true], ['4', true], ['3', false], ['2', false], ['1', false]]);
  assert.equal(VISIBLE_STRIPS, 3);
  assert.ok(html.indexOf('front') > html.lastIndexOf('dk-layer'), 'the front card comes last, over the strips');
});

test('a strip with a body opens; one without is plain', () => {
  assert.match(stripHTML({ title: 'Gate', body: '<p>x</p>' }), /^<details class="dk-strip"[^>]*><summary class="dk-head">/);
  assert.match(stripHTML({ title: 'Gate' }), /^<div class="dk-strip"/);
});

test('the summary lists every step with its duration, the total, and links only https', () => {
  const html = summaryHTML({ title: 'Deployed', total: '15s', steps: [{ title: 'Gate', time: '3s', href: 'https://example.test/g' }, { title: 'Check', time: '4s', href: 'javascript:alert(1)' }], log: 'Ready in 15s', stamp: '11:34:27' });
  assert.match(html, /<a href="https:\/\/example.test\/g"[^>]*>Gate<\/a> <b>3s<\/b>/);
  assert.doesNotMatch(html, /javascript:/);
  assert.match(text(html), /Deployed 15s .*Gate 3s .*Check 4s .*11:34:27 Ready in 15s/);
});

test('a deployed pull request ends in a summary card with every step and the total', () => {
  const row = pr(101), html = deckHTML(row);
  assert.match(html, /class="dk-card dk-summary" data-state="pass" data-phase="green"/);
  const summary = html.slice(html.indexOf('dk-summary'));
  for (const step of row.steps) assert.ok(text(summary).includes(`${step.label} ${duration(step.duration)}`), step.label);
  assert.match(summary, /<h4>Deployed<\/h4>/);
  assert.match(summary, /Ready in 57m 14s/);
  // The steps are the strips behind it, nearest three visible.
  assert.equal([...html.matchAll(/class="dk-layer" data-depth="[123]"/g)].length, 3);
  assert.equal([...html.matchAll(/data-fade="out"/g)].length, row.steps.length - 3);
});

test('a running pull request shows the active step as the large card, with a live clock and earlier steps behind', () => {
  const html = deckHTML(pr(102));
  const card = html.slice(html.indexOf('<article class="dk-card"'));
  assert.match(card, /data-state="running" data-phase="pink" data-step="check"/);
  assert.match(card, /data-dk-live="280"/);
  assert.match(card, /<div class="dk-field"[^>]*data-live="true"/);
  assert.equal([...html.matchAll(/<div class="dk-strip"[^>]*data-step="([a-z_]+)"/g)].map(m => m[1]).join(), 'card,builder,pr_opened,gate');
  assert.doesNotMatch(html, /dk-summary/);
});

test('a failed step turns its own card red with the reason in the log line and opens no dialog', () => {
  const row = pr(102);
  row.state = 'failed'; row.current_step = 'check';
  Object.assign(row.steps.find(step => step.step === 'check'), { state: 'fail', running: false, end: '2026-11-15T11:52:00.000Z', detail: 'Smoke test failed: /healthz answered 503' });
  const html = deckHTML(row);
  assert.match(html, /<article class="dk-card" data-state="fail" data-phase="pink" data-step="check"/);
  assert.match(html, /<p class="dk-log"><time>[0-9:]+<\/time> <span>Smoke test failed: \/healthz answered 503<\/span><\/p>/);
  assert.doesNotMatch(html, /dialog|modal|<button/);
  assert.match(css, /\.dk-card\[data-state="fail"\] \{[^}]*border-color: color-mix\(in srgb, var\(--dk-red\)/);
  // With no recorded reason the line still says which step failed and after how long.
  const step = row.steps.find(item => item.step === 'check'); step.detail = null;
  assert.equal(stepLog(step, row), 'Check failed after 4m 40s');
});

test('every step keeps its place in the old blocks, folded under "All steps and waits"', () => {
  const html = prHTML(pr(102));
  assert.match(html, /<div class="pl-deck" data-pl-deck>[^]*<details class="pl-all"><summary>All steps and waits<\/summary><ol class="pl-flow"/);
  assert.match(prHTML(pr(102), { all: true }), /<details class="pl-all" open>/);
  assert.equal([...html.matchAll(/class="pl-cell"/g)].length, 11);
});

const job = (extra = {}) => ({ job: 'job_1', machine_label: 'Studio', state: 'started', thread_id: 'thread-1', outcome_code: null, updated_at: '2026-11-11T10:00:00Z', run: null, ...extra });
const ended = (extra = {}) => ({ status: 'completed', started_at: '2026-11-11T09:46:00Z', ended_at: '2026-11-11T10:00:00Z', input_tokens: 10, output_tokens: 2, cost_micros: 5000, currency: 'USD', log_ref: null, ...extra });

test('in the Deck look the running run is a card and finished runs are strips behind it, with every control kept', () => {
  const jobs = [
    job({ job: 'job_1', run: ended() }), job({ job: 'job_2', state: 'failed', outcome_code: 'busy', thread_id: null }),
    job({ job: 'job_3', run: ended({ status: 'errored' }) }), job({ job: 'job_4', state: 'cancelled', outcome_code: 'machine_revoked', thread_id: null }),
    job({ job: 'job_5', run: { ...ended(), status: 'started', ended_at: null } }),
  ];
  const html = cardRunsHTML(jobs, '', null, true);
  assert.deepEqual(jobs.map(isLive), [false, false, false, false, true]);
  // Three strips stack behind the card; the oldest run folds into "earlier runs".
  assert.match(html, /<details class="dk-fold"><summary>1 earlier run<\/summary>/);
  assert.equal([...html.matchAll(/<li data-run="job_\d" data-state="[a-z]+" data-depth="(\d)">/g)].map(m => m[1]).join(), '3,3,2,1');
  const card = html.slice(html.indexOf('<article class="dk-card"'));
  assert.match(card, /data-state="running" data-phase="gold"/);
  assert.match(card, /<h4>Running<\/h4>/);
  assert.match(card, /<div class="dk-field"[^>]*data-live="true"/);
  assert.match(html, /data-state="fail"/);
  assert.match(text(html), /Ended with an error/);
  assert.match(text(html), /The machine had reached its hourly limit/);
  assert.match(html, /Tokens: 10 in · 2 out/);
});

test('with no run going, the latest finished run is the card in front and the others are strips', () => {
  const html = cardRunsHTML([job({ job: 'job_1', run: ended() }), job({ job: 'job_2', state: 'failed', outcome_code: 'busy', thread_id: null })], '', null, true);
  assert.match(html, /<li data-run="job_1" data-state="started" data-depth="1">/);
  const card = html.slice(html.indexOf('<article class="dk-card"'));
  assert.match(card, /data-state="fail"/);
  assert.match(card, /<h4>Did not start<\/h4>/);
  assert.match(card, /<span>The machine had reached its hourly limit<\/span>/);
  assert.doesNotMatch(card, /data-live="true"/);
  assert.equal([...html.matchAll(/<article class="dk-card"/g)].length, 1);
});

test('a run that waits for the machine shows a still card with Cancel, and an unclear one keeps its choice', () => {
  const html = cardRunsHTML([job({ job: 'job_1', state: 'queued', thread_id: null }), job({ job: 'job_2', state: 'uncertain', thread_id: null })], '', null, true);
  assert.deepEqual([...html.matchAll(/data-run-cancel="(job_\d)"/g)].map(m => m[1]), ['job_1']);
  assert.deepEqual([...html.matchAll(/data-run-resolve="(job_\d)"/g)].map(m => m[1]), ['job_2']);
  assert.match(html, /data-phase="blue"/);
  assert.equal([...html.matchAll(/data-live="true"/g)].length, 0, 'only a started run moves');
  assert.match(html, /Waiting for the machine to pick it up/);
  assert.match(html, /It started/);
});

test('without the Deck look the Runs list stays as it was', () => {
  const html = cardRunsHTML([job({ run: ended() })], '', null, false);
  assert.match(html, /<ul class="run-list"><li data-run="job_1" data-state="started"><p class="run-line"><span class="tag run-state">Finished<\/span>/);
  assert.doesNotMatch(html, /dk-/);
});

test('the board card colours its state word and shows a slim progress strip only while work moves', () => {
  const board = { slug: 'product', name: 'Product' }, base = { number: 7, version: 3, board: 'product', title: 'Ship', body: '', events: [], status: 'doing', need: 'working', assignee: 'conn:worker' };
  const view = patch => boardView({ board, me: 'user:owner', deck: true, canRemove: true, bots: [], cards: [{ ...base, ...patch }] });
  const phaseOf = html => html.match(/<article class="card[^"]*"(?: data-phase="([a-z]+)")?/)[1];
  assert.equal(phaseOf(view({})), 'blue');
  assert.match(view({}), /class="dk-progress" data-phase="blue"/);
  assert.equal(phaseOf(view({ need: 'checks' })), 'pink');
  assert.match(view({ need: 'checks' }), /class="dk-progress" data-phase="pink"/);
  for (const [patch, phase] of [[{ status: 'review', need: 'idle' }, 'violet'], [{ status: 'done', need: 'done' }, 'green']]) {
    assert.equal(phaseOf(view(patch)), phase);
    assert.doesNotMatch(view(patch), /dk-progress/);
  }
  assert.equal(phaseOf(view({ status: 'todo', need: 'idle' })), undefined);
  // The card stays draggable and keeps its words.
  assert.match(view({}), /draggable="true"[^>]*>[^]*<span data-card-state>Building<\/span><span aria-hidden="true">·<\/span><span data-card-status>Doing<\/span>/);
});

test('the card drawer state line carries the phase colour and the progress strip', () => {
  const card = { number: 7, board: 'product', version: 3, title: 'Ship', body: '', events: [], status: 'doing', need: 'working', assignee: 'conn:worker' };
  const html = renderDetails(card, { deck: true, me: 'user:owner', board: { slug: 'product' }, bots: [], people: {} }, { tab: 'details' });
  assert.match(html, /<i class="deck-board-dot idle" data-phase="blue" aria-hidden="true"><\/i>Building/);
  assert.match(html, /class="dk-progress" data-phase="blue"/);
  assert.match(html, /Move to…/);
});

// A fake page: canvases that count their draws, a window that records its timers.
function fakePage({ reduced }) {
  const draws = [], frames = [], intervals = [];
  const canvas = { width: 0, height: 0, ownerDocument: null, getContext: () => ({ setTransform() {}, clearRect() {}, beginPath() {}, arc() { draws.push(1); }, fill() {} }) };
  const field = { clientWidth: 140, clientHeight: 42, dataset: { state: 'running', live: 'true' }, classList: { contains: () => false }, canvas };
  canvas.parentElement = field;
  const clockNode = { dataset: { dkLive: '10' }, textContent: '' };
  const win = {
    devicePixelRatio: 1, matchMedia: () => ({ matches: reduced }), getComputedStyle: () => ({ getPropertyValue: () => '#7fb2f0' }),
    requestAnimationFrame: fn => frames.push(fn), cancelAnimationFrame() {}, setInterval: fn => intervals.push(fn) && intervals.length, clearInterval() {},
  };
  const root = { isConnected: true, ownerDocument: { defaultView: win }, querySelectorAll: selector => selector === '.dk-field canvas' ? [canvas] : selector === '[data-dk-live]' ? [clockNode] : [] };
  canvas.ownerDocument = root.ownerDocument;
  return { root, draws, frames, intervals, clockNode };
}

test('motion: a live field animates, with reduced motion it is drawn once as still dots, and a clock counts', () => {
  const live = fakePage({ reduced: false }), stop = startFields(live.root);
  assert.ok(live.draws.length > 0 && live.frames.length === 1, 'drawn once and scheduled');
  assert.equal(live.clockNode.textContent, '10s');
  assert.equal(live.intervals.length, 1);
  stop();
  const still = fakePage({ reduced: true }); startFields(still.root);
  assert.ok(still.draws.length > 0, 'still dots are drawn');
  assert.equal(still.frames.length, 0, 'no animation frame is requested');
  assert.deepEqual(startFields(null)(), undefined);
  assert.equal(typeof startFields({})(), 'undefined');
});

test('the style sheet: phase colours, monospace logs, thin borders, spring motion, and reduced motion turns it off', () => {
  for (const name of ['blue', 'violet', 'pink', 'gold', 'green']) assert.match(css, new RegExp(`--dk-${name}: #|--dk-${name}: var`), name);
  assert.match(css, /--dk-red: #/);
  assert.match(css, /--dk-mono: ui-monospace/);
  assert.match(css, /\.dk-log \{[^}]*var\(--dk-mono\)/);
  assert.match(css, /\.dk-time \{[^}]*var\(--dk-mono\)/);
  assert.match(css, /--dk-spring: cubic-bezier\(/);
  assert.match(css, /--dk-edge: rgba\(255, 255, 255, \.09\)/);
  assert.doesNotMatch(css, /italic/);
  assert.match(css, /@media \(prefers-reduced-motion: reduce\) \{[^]*\.dk-layer[^]*transition: none[^]*animation: none/);
  // Only the Deck look is styled.
  const rules = css.replace(/\/\*[^]*?\*\//g, '').split('}').map(rule => rule.split('{')[0].trim()).filter(selector => selector && !selector.startsWith('@') && !/^(from|to|50%)/.test(selector));
  const parts = selector => selector.split(/,(?![^(]*\))/).map(part => part.trim());
  const loose = rules.flatMap(parts).filter(part => !part.startsWith(':root[data-ui="deck"]'));
  assert.deepEqual(loose, []);
});

test('the sheet is linked in the page and the shared formatting lives in one place', () => {
  assert.match(read('index.html'), /deck-cards\.css/);
  assert.equal(duration(192), '3m 12s');
  assert.equal(clock('2026-11-15T10:30:00Z'), '11:30:00');
  assert.doesNotMatch(read('deck-pipeline.js'), /function duration|new Intl\.DateTimeFormat\('en-GB', \{ timeZone: ZONE, hour/);
});
