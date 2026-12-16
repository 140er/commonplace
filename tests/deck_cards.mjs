// Deck cards: the shared card, strip, stack, summary and progress pieces, and where each screen uses them.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import { cardHTML, stripHTML, stackHTML, summaryHTML, progressHTML, fieldHTML, startFields, snapshotFronts, settleFronts, duration, clock, VISIBLE_STRIPS } from '../commonplace/web/static/deck-cards.js';
import { deckHTML, frontOf, runsNow, stepLog, prHTML, pageHTML } from '../commonplace/web/static/deck-pipeline.js';
import { cardRunsHTML, cardRunsSlot, attachCardRuns, liveJobs, isWorking } from '../commonplace/web/static/cardruns.js';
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
  assert.match(stripHTML({ title: 'Gate', body: '<p>x</p>' }), /^<details class="dk-strip"[^>]*><summary><span class="dk-head">/);
  assert.match(stripHTML({ title: 'Gate' }), /^<div class="dk-strip"/);
});

test('the summary lists every step with its duration, the total, and links only https', () => {
  const html = summaryHTML({ title: 'Deployed', total: '15s', steps: [{ title: 'Gate', time: '3s', href: 'https://example.test/g' }, { title: 'Check', time: '4s', href: 'javascript:alert(1)' }], log: 'Ready in 15s', stamp: '11:34:27' });
  assert.match(html, /<span><a href="https:\/\/example.test\/g"[^>]*>Gate<\/a><\/span> <b>3s<\/b>/);
  assert.doesNotMatch(html, /javascript:/);
  assert.match(text(html), /Deployed 15s .*Gate 3s .*Check 4s .*11:34:27 Ready in 15s/);
});

test('a deployed pull request ends in a summary card with every step and the total', () => {
  const row = pr(101), html = deckHTML(row);
  assert.match(html, /class="dk-card dk-summary" data-state="pass" data-phase="green"/);
  const summary = html.slice(html.indexOf('dk-summary'));
  for (const step of row.steps) assert.ok(text(summary).includes(`${step.label}${step.step === 'backup_proof' ? ' after ready' : ''} ${duration(step.duration)}`), step.label);
  assert.match(summary, /<h4>Deployed<\/h4>/);
  assert.doesNotMatch(summary, /Ready in/, 'the total is the headline only, not repeated in the footer');
  assert.match(summary, /<p class="dk-log"><time>[0-9:]{8}<\/time> <span>Ready<\/span><\/p>/, 'the footer is the ready moment');
  // The summary stands alone: its steps are not repeated as strips behind it.
  assert.doesNotMatch(html, /dk-layer|dk-strip/);
  assert.match(html, /<ul class="dk-steps">/);
  assert.doesNotMatch(css, /\.dk-steps li \{[^}]*(?<!-)border: 1px/);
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
  assert.doesNotMatch(html, /dialog|modal/);
  assert.doesNotMatch(html, /<button/, 'no control on a failed card: the earlier steps are a plain fold');
  assert.match(css, /\.dk-card\[data-state="fail"\] \{[^}]*border-color: color-mix\(in srgb, var\(--dk-red\)/);
  // With no recorded reason the line still says which step failed and after how long.
  const step = row.steps.find(item => item.step === 'check'); step.detail = null;
  assert.equal(stepLog(step, row), 'Check failed after 4m 40s');
});

test('the front card names where to read more and how long the step waited; a queued step fills nothing', () => {
  const row = pr(102);
  const gate = row.steps.find(step => step.step === 'gate');
  row.current_step = 'gate'; Object.assign(gate, { state: 'queued', running: false, duration: null, end: null, ref: 'https://example.test/gate' });
  gate.wait = { seconds: 515, ongoing: false, overlap: false };
  const html = deckHTML(row);
  assert.match(html, /<p class="dk-meta"><a href="https:\/\/example.test\/gate"[^>]*>Gate verdict<\/a> · waited 8m 35s before it<\/p>/);
  assert.match(html, /data-progress="0.000"/);
  assert.doesNotMatch(html, /data-live="true"/);
  // A step that passed fills its field; the running one travels.
  assert.match(deckHTML(pr(102)), /<div class="dk-field"[^>]*data-live="true"(?![^>]*data-progress)/);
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
  const html = cardRunsHTML(jobs, '', null, true, true);
  assert.deepEqual(liveJobs(jobs, true).map(item => item.job), ['job_5']);
  // Three strips stack behind the card; the oldest run folds into "earlier runs".
  assert.match(html, /<details class="dk-fold"><summary>1 earlier run<\/summary>/);
  assert.equal([...html.matchAll(/<li data-run="job_\d" data-state="[a-z]+" data-depth="(\d)">/g)].map(m => m[1]).join(), '1,2,3,3');
  assert.ok(html.indexOf('<h4>Running</h4>') < html.indexOf('data-depth="1"'), 'the live run comes first, the strips after it');
  const card = html.slice(html.indexOf('<article class="dk-card"'));
  assert.match(card, /data-state="running" data-phase="blue"/, 'a live run wears the card\'s phase (blue while Building), not gold');
  assert.match(card, /<h4>Running<\/h4>/);
  assert.match(card, /<div class="dk-field"[^>]*data-live="true"/);
  assert.match(card, /data-dk-live="/);
  assert.match(html, /data-state="fail"/);
  assert.match(text(html), /Ended with an error/);
  assert.match(text(html), /The machine had reached its hourly limit/);
  assert.match(html, /Tokens: 10 in · 2 out/);
});

test('a start whose end was never reported only moves while its card is being worked on', () => {
  const open = job({ job: 'job_1', run: { ...ended(), status: 'started', ended_at: null }, updated_at: '2026-11-10T10:00:00Z' });
  assert.equal(isWorking({ status: 'doing', need: 'working' }), true);
  assert.equal(isWorking({ status: 'review', need: 'idle' }), false);
  assert.equal(isWorking(null), false);
  assert.deepEqual(liveJobs([open], true).map(item => item.job), ['job_1']);
  assert.deepEqual(liveJobs([open], false), []);
  // Only the newest of several open starts can be the live one.
  assert.deepEqual(liveJobs([open, { ...open, job: 'job_2' }], true).map(item => item.job), ['job_2']);
  const quiet = cardRunsHTML([open], '', null, true, false);
  assert.doesNotMatch(quiet, /data-live="true"|data-dk-live|<h4>Running<\/h4>/);
  assert.match(quiet, /<h4>No end reported<\/h4>/);
  assert.match(text(quiet), /Started, and nothing more was reported/);
  assert.doesNotMatch(text(quiet), /Started 14h ago/);
  assert.equal([...quiet.matchAll(/<div class="dk-field/g)].length, 0, 'no field to animate');
  const alive = cardRunsHTML([open], '', null, true, true);
  assert.match(alive, /<h4>Running<\/h4>[^]*data-live="true"/);
  // A start that never reported anything at all (no ledger row) is never live either.
  assert.deepEqual(liveJobs([job({ run: null })], true), []);
});

test('with no run going, a failure is the card in front (still, no field) and a clean run is just a strip', () => {
  const failed = cardRunsHTML([job({ job: 'job_1', run: ended() }), job({ job: 'job_2', state: 'failed', outcome_code: 'busy', thread_id: null })], '', null, true);
  assert.match(failed, /<li data-run="job_1" data-state="started" data-depth="1">/);
  const card = failed.slice(failed.indexOf('<article class="dk-card"'));
  assert.match(card, /data-state="fail"/);
  assert.match(card, /<h4>Did not start<\/h4>/);
  assert.match(card, /<span>The machine had reached its hourly limit<\/span>/);
  assert.doesNotMatch(failed, /dk-field|data-live="true"/);
  const clean = cardRunsHTML([job({ run: ended() })], '', null, true);
  assert.doesNotMatch(clean, /<article/);
  assert.match(clean, /<li data-run="job_1" data-state="started" data-depth="1"><details class="dk-strip" data-state="pass"/);
  assert.equal([...clean.matchAll(/ago/g)].length <= 1, true, 'the age shows once');
});

test('a failed strip shows its reason on a second line and the quiet ledger drops "not reported"', () => {
  const html = cardRunsHTML([job({ job: 'job_1', state: 'failed', outcome_code: 'busy', thread_id: null }), job({ job: 'job_2', run: ended({ status: 'errored' }) }), job({ job: 'job_3', run: { ...ended(), status: 'started', ended_at: null, input_tokens: null, output_tokens: null, cost_micros: null } })], '', null, true, true);
  assert.match(html, /<p class="dk-note">The machine had reached its hourly limit<\/p>/);
  // An error that reported no reason says so quietly, with the log link; red is only for a real reason.
  assert.doesNotMatch(html, /The run reported an error before it ended/);
  assert.match(html, /<p class="dk-note dk-quiet">No reason reported<\/p>/);
  const logged = cardRunsHTML([job({ job: 'job_1', run: ended({ status: 'errored', log_ref: 'https://logs.example.test/run/1' }) }), job({ job: 'job_2', run: { ...ended(), status: 'started', ended_at: null } })], '', null, true, true);
  assert.match(logged, /<p class="dk-note dk-quiet">No reason reported · <a href="https:\/\/logs.example.test\/run\/1"[^>]*>Log<\/a><\/p>/);
  assert.doesNotMatch(html, /not reported/);
  assert.doesNotMatch(html, /run-thread"/, 'the thread is one quiet code label, not a field row');
  // The thread stays on a failed strip, under its reason.
  const failed = cardRunsHTML([job({ job: 'job_9', run: ended({ status: 'errored' }), thread_id: 'thread-cc33' }), job({ job: 'job_8', run: { ...ended(), status: 'started', ended_at: null } })], '', null, true, true);
  assert.match(failed, /<p class="dk-note dk-quiet">No reason reported<\/p><p class="dk-note dk-thread">Thread <code class="run-thread-id" title="Agent thread">thread-cc33<\/code><\/p>/);
});

test('a start that waits is an empty still field with its own mark; only a started run is "running"', () => {
  // Every live state wears the card's phase (blue while Building); the marks tell the states apart, not violet or pink.
  const kinds = { queued: ['queued', 'queued ', ' ago', 'Queued'], leased: ['leased', 'picked up ', ' ago', 'Picked up'], starting: ['starting', 'starting for ', '', 'Starting'], uncertain: ['unclear', 'not clear for ', '', 'Not clear'] };
  for (const [state, [shown, before, after, title]] of Object.entries(kinds)) {
    const html = cardRunsHTML([job({ job: 'job_1', state, thread_id: null })], '', null, true);
    const card = html.slice(html.indexOf('<article class="dk-card"'));
    assert.match(card, new RegExp(`^<article class="dk-card" data-state="${shown}"`), state);
    assert.match(card, new RegExp(`<svg class="dk-mark" data-state="${shown}"`), state);
    assert.match(card, new RegExp(`<h4>${title}</h4>`), state);
    assert.doesNotMatch(card, /dk-field/, `${state}: the header time and the log line say it, so no empty field`);
    assert.doesNotMatch(card, /data-state="running"/, state);
    // The time keeps counting on the one-second clock, with its words around it; the field stays still.
    assert.match(card, new RegExp(`<span class="dk-time"><span class="dk-so-far">${before.trim()} </span><span data-dk-live="[0-9]+">[^<]+</span>${after ? `<span class="dk-so-far">${after}</span>` : ''}</span>`), state);
    if (state === 'uncertain') assert.doesNotMatch(card, /data-phase/, 'an unclear run is neutral'); else assert.match(card, /data-phase="blue"/, state);
  }
  assert.equal(new Set(['queued', 'leased', 'starting'].map(state => cardRunsHTML([job({ state, thread_id: null })], '', null, true).match(/<svg class="dk-mark"[^]*?<\/svg>/)[0])).size, 3, 'three different marks');
  assert.match(cardRunsHTML([job({ state: 'uncertain', thread_id: null })], '', null, true), /<path d="M6\.3 6\.4a1\.7 1\.7 0 1 1 2\.5 1\.5/, 'a question mark, not the clock');
  const started = cardRunsHTML([job({ job: 'job_2', run: { ...ended(), status: 'started', ended_at: null } })], '', null, true, true);
  assert.match(started, /<article class="dk-card" data-state="running" data-phase="blue"/);
  assert.match(cardRunsHTML([job({ run: { ...ended(), status: 'started', ended_at: null } })], '', null, true, true, new Set(), 'pink'), /data-state="running" data-phase="pink"/);
  assert.match(started, /<svg class="dk-mark" data-state="running"/);
  assert.match(started, /data-live="true"/);
  assert.match(text(started), /Running/);
  assert.doesNotMatch(text(started), /Running on Studio/);
  assert.match(text(started), /Started on Studio/);
  assert.doesNotMatch(started.slice(started.indexOf('dk-log')), /run-line">Studio/, 'the machine is named once');
});

test('waiting runs keep Cancel and the owner\'s choice', () => {
  const html = cardRunsHTML([job({ job: 'job_1', state: 'queued', thread_id: null }), job({ job: 'job_2', state: 'uncertain', thread_id: null })], '', null, true);
  assert.deepEqual([...html.matchAll(/data-run-cancel="(job_\d)"/g)].map(m => m[1]), ['job_1']);
  assert.deepEqual([...html.matchAll(/data-run-resolve="(job_\d)"/g)].map(m => m[1]), ['job_2']);
  assert.match(html, /Waiting for the machine to pick it up/);
  assert.match(html, /It started/);
});

test('ages and durations are told apart: "ran 14m 00s" for a run, "21h ago" for a start', () => {
  const html = cardRunsHTML([job({ job: 'job_1', run: ended() }), job({ job: 'job_2', state: 'failed', outcome_code: 'busy', thread_id: null, updated_at: '2020-01-01T00:00:00Z' })], '', null, true);
  assert.match(html, /<span class="dk-time">[0-9a-z]+ ago<\/span>/, 'the header keeps the title and the age');
  assert.match(html, /<p class="dk-note dk-figures">ran 14m 00s · cost 0\.005 USD<\/p>/, 'the run time and cost take a line of their own, labelled');
  assert.doesNotMatch(html, /dk-ran\b|dk-cost/);
  assert.match(html, /<span class="dk-time">[0-9]+[dmyh] ago<\/span>/);
});

test('a pipeline strip keeps its link and duration, and a failed run says how many steps never ran', () => {
  const row = pr(102), html = deckHTML(row);
  assert.doesNotMatch(html, /dk-range/, 'the clock range stays in "All steps and waits"');
  assert.match(html, /<span class="dk-time">took [0-9ms ]+<\/span>/, 'a duration is labelled, so it does not read as a second wait');
  assert.match(html, /<span class="dk-link"><a href="https:\/\/[^"]+"[^>]*>(Gate verdict|Check log|Pull request)<\/a><\/span>/);
  const failed = pr(102);
  failed.state = 'failed'; failed.current_step = 'check';
  Object.assign(failed.steps.find(step => step.step === 'check'), { state: 'fail', running: false, detail: 'Check failed' });
  assert.match(deckHTML(failed), /<p class="dk-meta">[^<]*6 steps not run<\/p>/);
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

test('a board strip goes only to a card a bot is working on, never by list position, and none while a card is open', () => {
  const board = { slug: 'product', name: 'Product' }, base = { version: 3, board: 'product', body: '', events: [], status: 'doing', need: 'working' };
  // Two Building cards: the first is held by a person, the second by a bot.
  const cards = [{ ...base, number: 1, title: 'One', assignee: 'user:owner' }, { ...base, number: 2, title: 'Two', assignee: 'conn:worker' }, { ...base, number: 3, title: 'Three', need: 'idle', status: 'todo', assignee: 'conn:worker' }];
  const view = patch => boardView({ board, me: 'user:owner', deck: true, canRemove: true, bots: [], cards, ...patch });
  const strips = html => html.split('<article class="card').slice(1).map(card => `${card.match(/data-card="(\d)"/)[1]}:${/dk-progress/.test(card) ? 'strip' : 'none'}`).join();
  assert.equal(strips(view({})), '1:none,2:strip,3:none');
  assert.equal(strips(view({ cards: [{ ...cards[0], assignee: 'conn:a' }, { ...cards[1], assignee: 'conn:b' }, cards[2]] })), '1:strip,2:strip,3:none', 'every card with a bot at work, not just one');
  assert.match(view({}), /aria-label="Building: a bot is working on it"/);
  // With a card open (any #/card/N route) nothing on the board moves behind it.
  assert.equal(strips(view({ drawer: true })), '1:none,2:none,3:none');
  assert.equal(strips(view({ selected: 2 })), '1:none,2:strip,3:none', 'a selected card alone does not stop it; the open route does');
  // Strips start at their own point of the wave, so several do not sweep in step.
  const two = view({ cards: [{ ...cards[0], assignee: 'conn:a' }, { ...cards[1], assignee: 'conn:b' }, cards[2]] });
  assert.deepEqual([...two.matchAll(/data-seed="(\d+)"/g)].map(m => m[1]), ['1', '2']);
});

test('the card drawer state line carries the phase colour; the drawer has no strip of its own', () => {
  const card = { number: 7, board: 'product', version: 3, title: 'Ship', body: '', events: [], status: 'doing', need: 'working', assignee: 'conn:worker' };
  const html = renderDetails(card, { deck: true, me: 'user:owner', board: { slug: 'product' }, bots: [], people: {} }, { tab: 'details' });
  assert.match(html, /<i class="deck-board-dot idle" data-phase="blue" aria-hidden="true"><\/i>Building/);
  assert.doesNotMatch(html, /dk-progress|dk-field/, 'what moves in the drawer is the running card in its Runs');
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
  for (const name of ['blue', 'violet', 'pink', 'teal', 'gold', 'green']) assert.match(css, new RegExp(`--dk-${name}: #|--dk-${name}: var`), name);
  assert.match(css, /--dk-red: #/);
  assert.match(css, /--dk-mono: var\(--mono\)/, 'the deck uses the bundled Geist Mono like the rest of the Deck');
  assert.match(css, /\.dk-log \{[^}]*var\(--dk-mono\)/);
  assert.match(css, /\.dk-time \{[^}]*var\(--dk-mono\)/);
  assert.match(css, /--dk-spring: cubic-bezier\(/);
  assert.match(css, /--dk-edge: rgba\(255, 255, 255, \.09\)/);
  assert.doesNotMatch(css, /italic/);
  // Depth fades a strip's surface, never its words: no opacity on a layer that holds text, and a still chevron under reduced motion.
  assert.doesNotMatch(css, /\.dk-layer\[data-depth="[23]"\][^}]*opacity/);
  assert.doesNotMatch(css, /\.dk-runs > li\[data-depth[^}]*opacity/);
  assert.match(css, /--dk-sink: 70%/);
  assert.match(css, /prefers-reduced-motion: reduce\) \{[^]*\.pl-all > summary::before, :root\[data-ui="deck"\] details\.dk-strip > summary \.dk-head::after \{ transition: none; \}/);
  assert.match(css, /details\.dk-strip\[open\] > summary \.dk-head::after \{ transform: rotate\(-135deg\)/);
  assert.match(css, /\.dk-note \{[^}]*-webkit-line-clamp: 2/);
  assert.doesNotMatch(css, /\.dk-stack \{[^}]*max-width/);
  assert.doesNotMatch(css, /\.pl-all > summary::before\)/);
  assert.match(css, /:is\(\.dk-card, [^)]*\) \{ --dk-c: var\(--ink3\); \}/);
  assert.doesNotMatch(css.match(/:is\(\.dk-card, [^)]*\) \{ --dk-c: var\(--ink3\); \}/)[0], /data-card-state/, 'the state word inherits the card colour');
  assert.match(css, /\.deck-card-drawer \.ctx-body \{ padding-bottom: 108px; \}/);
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

test('a running step labels its counting time "so far" and the front card lists what is left', () => {
  const html = deckHTML(pr(102));
  assert.match(html, /<span class="dk-time"><span class="dk-so-far">so far <\/span><span data-dk-live="280">4m 40s<\/span><\/span>/);
  assert.match(html, /<p class="dk-meta dk-next">Next: Merge into develop, Deploy: snapshot \+4<\/p>/);
  assert.doesNotMatch(deckHTML(pr(101)), /dk-next|so far/);
});

test('with two pull requests running only the first moves: the other rests, its mark holds still', () => {
  const a = pr(102), b = structuredClone(a); b.pr = 109;
  const html = pageHTML({ prs: [a, b] });
  const cards = html.split('<article class="dk-card"').slice(1).map(chunk => `${/^[^>]* data-rest/.test(chunk) ? 'rest' : 'moves'}:${chunk.match(/<div class="dk-field"[^>]*data-live="(true|false)"/)[1]}`);
  assert.deepEqual(cards, ['moves:true', 'rest:false']);
  assert.doesNotMatch(css, /dk-pulse/, 'one motion per card: the field sweeps, the mark is a still dot');
});

test('the summary is a compact unoutlined list, two columns wide and one on a phone, with the total as its headline', () => {
  assert.match(css, /\.dk-steps \{[^}]*column-count: 2/, 'each column reads in step order');
  assert.match(css, /\.dk-steps li \{ break-inside: avoid;/);
  assert.match(css, /@media \(max-width: 699px\) \{[^]*\.dk-steps \{ column-count: 1; \}/);
  assert.match(css, /\.dk-summary \.dk-time \{[^}]*font-size: 15px/);
  assert.match(read('deck-pipeline.css'), /\.pl-stats \{ display: grid; grid-template-columns: repeat\(2, minmax\(0, 1fr\)\)/);
  assert.match(css, /\.dk-card:is\(\[data-state="queued"\], \[data-state="leased"\], \[data-state="starting"\]\)\[data-phase\] :is\(\.dk-mark, h4\) \{ color: var\(--dk-c\); \}/);
});

test('a finished step slides into the stack: its strip animates from the old front card, never under reduced motion', () => {
  const animations = [];
  const rect = (left, top, width, height) => ({ left, top, width, height });
  const stack = (key, front, strip) => ({
    dataset: { key },
    querySelector: selector => selector === '.dk-front .dk-card[data-step]' || selector === '.dk-front .dk-card' ? front : null,
    querySelectorAll: selector => selector.startsWith('.dk-layer[data-depth="1"]') && strip ? [strip] : [],
  });
  const front = { dataset: { step: 'gate' }, getBoundingClientRect: () => rect(20, 300, 600, 130) };
  const rootWith = (stacks, reduced) => ({ ownerDocument: { defaultView: { matchMedia: () => ({ matches: reduced }) } }, querySelectorAll: () => stacks });
  const before = snapshotFronts(rootWith([stack('o/r#1', front, null)], false));
  assert.deepEqual([...before.keys()], ['o/r#1']);
  const strip = { dataset: { step: 'gate' }, getBoundingClientRect: () => rect(30, 270, 580, 38), animate: (frames, options) => animations.push({ frames, options }) };
  const next = { dataset: { step: 'check' } };
  assert.equal(settleFronts(rootWith([stack('o/r#1', next, strip)], false), before), 1);
  assert.equal(animations[0].options.duration, 360);
  assert.match(animations[0].frames[0].transform, /^translate\(-10px, 30px\) scale\(/);
  assert.equal(animations[0].frames[1].transform, 'none');
  assert.equal(settleFronts(rootWith([stack('o/r#1', next, strip)], true), before), 0, 'reduced motion skips it');
  assert.equal(settleFronts(rootWith([stack('o/r#1', front, strip)], false), before), 0, 'the same step still in front does not move');
});

test('the clock counts every live time: a waiting start keeps counting while its field stays still', () => {
  const page = fakePage({ reduced: false }), real = Date.now;
  page.clockNode.dataset.dkLive = '14';
  let now = 1_000_000; Date.now = () => now;
  try {
    const stop = startFields(page.root);
    assert.equal(page.clockNode.textContent, '14s');
    now += 20 * 60 * 1000; page.intervals[0]();
    assert.equal(page.clockNode.textContent, '20m 14s');
    stop();
  } finally { Date.now = real; }
});

test('the step a pull request is waiting on is the front card, "Waiting to start", with the finished steps behind it', () => {
  const row = pr(102);
  row.current_step = 'merge';
  const check = row.steps.find(step => step.step === 'check');
  Object.assign(check, { state: 'pass', running: false, end: '2026-11-15T11:50:00.000Z', duration: 280 });
  const merge = row.steps.find(step => step.step === 'merge');
  Object.assign(merge, { present: false, state: 'pending', wait: { seconds: 600, ongoing: true, overlap: false } });
  const html = deckHTML(row);
  const card = html.slice(html.indexOf('<article class="dk-card"'));
  assert.match(card, /^<article class="dk-card" data-state="pending" data-phase="teal" data-step="merge"/);
  assert.match(card, /<h4>Merge into develop<\/h4>/);
  assert.doesNotMatch(card, /dk-field/, 'a step that has not started has no field to fill');
  assert.match(card, /<span class="dk-time"><span class="dk-so-far">waiting <\/span><span data-dk-live="600">10m 00s<\/span><\/span>/);
  assert.match(card, /<span>Waiting to start<\/span>/);
  assert.doesNotMatch(card, /Not started yet|waiting 10m 00s so far/, 'no invented reason, and the wait is not said twice');
  assert.match(card, /Next: Deploy: snapshot, Deploy: rollback image \+3/);
  assert.equal([...html.matchAll(/<div class="dk-strip"[^>]*data-step="([a-z_]+)"/g)].map(m => m[1]).join(), 'card,builder,pr_opened,gate,check');
  assert.doesNotMatch(card, /data-state="running"/);
  Object.assign(merge, { detail: 'Waiting for the deploy go' });
  assert.match(deckHTML(row), /<span>Waiting for the deploy go<\/span>/, 'a reason shows only when the server sends one');
});

test('a strip keeps its step detail on its header line, shows a wait only where it differs; a failed card names its state', () => {
  const html = deckHTML(pr(102));
  assert.match(html, /<span class="dk-detail">Verdict: PASS<\/span>(<span class="dk-wait">waited [0-9ms ]+<\/span>)?<span class="dk-time">/);
  // "waited" shows only where it differs from the strip ahead: a column of the same wait is noise.
  const waits = [...html.matchAll(/<span class="dk-wait">(waited [0-9ms ]+)<\/span>/g)].map(m => m[1]);
  assert.equal(new Set(waits).size, waits.length, 'no repeated wait');
  assert.ok(waits.length < [...html.matchAll(/class="dk-strip"/g)].length);
  assert.match(css, /\.dk-strip \.dk-time \{ color: var\(--ink\); font-weight: 500; \}/);
  const failed = pr(102);
  failed.state = 'failed'; failed.current_step = 'check';
  Object.assign(failed.steps.find(step => step.step === 'check'), { state: 'fail', running: false, duration: 24, detail: 'Check failed' });
  assert.match(deckHTML(failed), /<span class="dk-time">Failed · 24s<\/span>/);
  assert.match(css, /\.pl-pr\[data-state="failed"\] > summary \.pl-pill \{ color: var\(--dk-red\)/);
});

test('a finished run strip shows its thread on the collapsed line, and tokens stay behind the chevron', () => {
  const html = cardRunsHTML([job({ run: ended() })], '', null, true);
  assert.match(html, /<p class="dk-note dk-thread">Thread <code class="run-thread-id" title="Agent thread">thread-1<\/code><\/p>/);
  assert.doesNotMatch(html.split('<div class="dk-strip-body">')[1].split('</div>')[0], /run-thread-id/, 'not repeated in the body');
  assert.match(html, /Tokens: 10 in · 2 out/);
});

test('an open strip and the fold stay open when the list is drawn again', async () => {
  globalThis.document = { documentElement: { dataset: { ui: 'deck' } } };
  try {
    const jobs = [1, 2, 3, 4, 5].map(n => job({ job: `job_${n}`, thread_id: `thread-${n}`, run: ended() }));
    const opened = new Set(['job_5', 'fold']);
    const html = cardRunsHTML(jobs, '', null, true, false, opened);
    assert.match(html, /<details class="dk-fold" open>/);
    assert.match(html, /<li data-run="job_5"[^>]*><details class="dk-strip" data-state="pass" open>/);
    assert.equal([...html.matchAll(/<details class="dk-strip"[^>]* open>/g)].length, 1, 'only the opened strip');
    // The slot remembers what the person opens, and the next draw (the panel rebuilt from the cache) keeps it.
    const card = { board: 'qa', number: 41, status: 'todo', need: 'idle' };
    const handlers = {}, slot = { hidden: true, innerHTML: '', isConnected: true, addEventListener: (type, fn) => { handlers[type] = fn; }, querySelector: () => null };
    await attachCardRuns({ querySelector: () => slot }, card, { api: async path => path.includes('/options') ? null : jobs });
    assert.doesNotMatch(slot.innerHTML, / open>/);
    const toggled = (id, isOpen) => handlers.toggle({ target: { open: isOpen, classList: { contains: name => name === 'dk-strip' }, closest: () => ({ dataset: { run: id } }) } });
    toggled('job_4', true);
    assert.match(cardRunsSlot(card), /<li data-run="job_4"[^>]*><details class="dk-strip" data-state="pass" open>/);
    handlers.toggle({ target: { open: true, classList: { contains: name => name === 'dk-fold' } } });
    assert.match(cardRunsSlot(card), /<details class="dk-fold" open>/);
    toggled('job_4', false);
    assert.doesNotMatch(cardRunsSlot(card), /<details class="dk-strip"[^>]* open>/);
  } finally { delete globalThis.document; }
});

test('older steps leave a cue: "N earlier steps" opens the blocks that hold them', () => {
  const html = deckHTML(pr(102));
  assert.match(html, /^<details class="dk-earlier"><summary>1 earlier step<\/summary><div class="dk-earlier-list"><div class="dk-strip" data-state="pass" data-phase="blue" data-step="card">/);
  assert.match(deckHTML(pr(102), { earlier: true }), /^<details class="dk-earlier" open>/);
  assert.equal([...html.matchAll(/class="dk-layer" data-depth/g)].length, 3, 'the nearest three still stack behind the card');
  assert.equal([...html.matchAll(/data-fade/g)].length, 0, 'older steps open in place instead of fading');
  assert.doesNotMatch(deckHTML(pr(103)), /dk-earlier/);
  assert.doesNotMatch(deckHTML(pr(101)), /dk-earlier/);
});

test('the pull request that moves is the one whose front step really runs', () => {
  const waiting = pr(102);
  waiting.current_step = 'merge';
  Object.assign(waiting.steps.find(step => step.step === 'check'), { state: 'pass', running: false });
  Object.assign(waiting.steps.find(step => step.step === 'merge'), { present: false, state: 'pending' });
  const running = structuredClone(pr(102)); running.pr = 120;
  assert.equal(frontOf(waiting).step, 'merge');
  assert.equal(runsNow(waiting), false);
  assert.equal(runsNow(running), true);
  const fields = pageHTML({ prs: [waiting, running] }).match(/<div class="dk-field"[^>]*data-live="(true|false)"/g).map(field => field.includes('data-live="true"'));
  assert.deepEqual(fields, [true], 'the waiting card has no field; the running one sweeps');
});

test('strips carry their phase colour on the mark, runs stack by overlapping, and the still strip is a track', () => {
  assert.match(css, /\.dk-strip\[data-phase\] \.dk-mark \{ color: var\(--dk-c\); \}/);
  assert.match(css, /\.dk-runs > li\[data-depth\] \{ margin-top: -6px; \}/);
  assert.match(css, /\.dk-runs > li\[data-depth="1"\] \{ z-index: 4;/);
  assert.match(css, /\.dk-runs > li:has\(> details\[open\]\) \{ z-index: 6; \}/);
  assert.doesNotMatch(css, /\.dk-runs > li\[data-depth="[123]"\] \{[^}]*margin-inline/);
  assert.match(css, /\.dk-wait \+ \.dk-range/);
  assert.match(css, /@media \(max-width: 699px\) \{[^]*:is\(\.dk-range, \.dk-detail\) \{ display: none; \}/);
  // On a phone the wait moves from the strip header to the strip's one-line note, so the step name keeps the width.
  assert.match(css, /@media \(max-width: 699px\) \{[^]*:is\(\.dk-layer, \.dk-earlier-list\) \.dk-wait \{ display: none; \}[^]*:is\(\.dk-layer, \.dk-earlier-list\) \.dk-note \{ display: block;/);
});

test('a strip keeps the wait as its own span, apart from the clock range', () => {
  assert.match(stripHTML({ title: 'Gate', wait: 'waited 10s', range: '10:00:00–10:00:05', time: '5s' }), /<span class="dk-wait">waited 10s<\/span><span class="dk-range">10:00:00–10:00:05<\/span>/);
});

test('the summary names a step that began after ready, so the headline reconciles', () => {
  const html = deckHTML(pr(101));
  assert.match(html, /<span><span>Backup proof<\/span> <small>after ready<\/small><\/span> <b>55s<\/b>/);
  assert.equal([...html.matchAll(/after ready/g)].length, 1);
});

test('an unreachable machine: a queued run waits, a picked-up, starting or started one is "not clear"; every time keeps counting', () => {
  const jobs = [job({ job: 'job_1', state: 'queued', thread_id: null }), job({ job: 'job_2', state: 'starting', thread_id: null }), job({ job: 'job_3', run: { ...ended(), status: 'started', ended_at: null } })];
  // "No machine" and "not attested" are as unreachable as a gone worker or a switched-off machine.
  for (const refusal of ['worker_unavailable', 'machine_unavailable', 'no_machine', 'binding_not_attested']) {
    const html = cardRunsHTML(jobs, '', { configured: true, refusal }, true, true);
    const [queued, starting, started] = html.split('<article class="dk-card"').slice(1);
    assert.equal(html.split('<article class="dk-card"').length, 4, refusal);
    // A queued run stays "Queued" and says what it waits for.
    assert.match(queued, /^ data-state="queued"/, refusal);
    assert.match(queued, /<h4>Queued<\/h4>/);
    assert.match(queued, /Waits until the machine can be reached/);
    assert.match(queued, /<span class="dk-so-far">queued <\/span><span data-dk-live="[0-9]+">[^<]+<\/span><span class="dk-so-far"> ago<\/span>/);
    for (const card of [starting, started]) {
      assert.match(card, /^ data-state="unclear"/, refusal);
      assert.match(card, /<h4>Not clear<\/h4>/);
      assert.doesNotMatch(card, /dk-field|data-state="running"/, 'no field, no running mark');
      assert.match(card, /<span class="dk-so-far">started <\/span><span data-dk-live="[0-9]+">[^<]+<\/span><span class="dk-so-far"> ago<\/span>/, 'its age keeps counting');
      assert.match(card, /cannot be reached, so this run cannot be followed/);
    }
    assert.deepEqual([...html.matchAll(/data-run-cancel="(job_\d)"/g)].map(m => m[1]), ['job_1', 'job_2'], 'Cancel stays');
  }
  // A reachable machine is unchanged, and a running card counts "so far".
  const reachable = cardRunsHTML(jobs, '', { configured: false, refusal: null, machines: [] }, true, true);
  assert.match(reachable, /data-state="running"/);
  assert.match(reachable, /<span class="dk-so-far">so far <\/span><span data-dk-live="[0-9]+">/);
  assert.match(cardRunsHTML(jobs, '', { configured: true, refusal: 'active_start' }, true, true), /data-state="running"/);
  const choice = cardRunsHTML([job({ job: 'job_4', state: 'uncertain', thread_id: null })], '', { configured: true, refusal: 'worker_unavailable' }, true);
  assert.match(choice, /data-run-resolve="job_4"/);
});

test('failed strips keep a red mark and reason, not a red border; a finished run shows its cost on its figures line', () => {
  assert.doesNotMatch(css, /\.dk-strip\[data-state="fail"\] \{[^}]*border-color/);
  const html = cardRunsHTML([job({ run: ended() }), job({ job: 'job_2', run: ended({ status: 'errored', cost_micros: null }) })], '', null, true);
  assert.match(html, /<p class="dk-note dk-figures">ran 14m 00s · cost 0\.005 USD<\/p>/);
  assert.equal([...html.matchAll(/cost 0\.005/g)].length, 1, 'only a reported cost shows');
  assert.match(html, /Tokens: 10 in · 2 out/);
});

test('a pipeline strip repeats its wait on the one-line note for a phone, where the header has no room', () => {
  const html = deckHTML(pr(102));
  assert.match(html, /<span class="dk-wait">waited [0-9ms ]+<\/span>[^]*?<p class="dk-note">waited [0-9ms ]+<\/p>/);
});

test('the run figures sit on their own line on every screen, and a phone lines the durations up on the right', () => {
  const phone = css.match(/@media \(max-width: 699px\) \{[^]*?\n\}/)[0];
  assert.match(css, /\.dk-note\.dk-figures \{ margin-bottom: 6px; font-family: var\(--dk-mono\); \}/);
  assert.doesNotMatch(css, /dk-ran\b|dk-cost/);
  assert.match(phone, /\.dk-strip \.dk-head \.dk-time \{ margin-left: auto; \}/);
  assert.match(read('deck-pipeline.css'), /\.pl-nowrap \{ white-space: nowrap; \}/);
  assert.match(prHTML(pr(102)), /<span class="pl-nowrap">[0-9ms ]+<\/span>/, 'the slowest step\'s duration does not break inside itself');
});

test('the Deck says each problem once and lets the link point: refusal sentences, the unclear prompt and the run line', () => {
  globalThis.document = { documentElement: { dataset: { ui: 'deck' } } };
  try {
    const refused = refusal => text(cardRunsHTML([], '', { configured: false, refusal, machines: [] }, true)).replaceAll('&#39;', "'").replaceAll('&gt;', '>');
    assert.equal(refused('worker_unavailable'), "Runs No bot run has started on this card. The machine's worker connection is not available. Open Admin > Runner machines");
    assert.match(refused('no_machine'), /^Runs No bot run has started on this card\. No runner machine is set up, so a bot cannot run this card yet\. Open Admin > Runner machines$/);
    assert.match(refused('machine_unavailable'), /switched off, removed or not attested\. Open Admin > Runner machines$/);
    assert.doesNotMatch(refused('worker_unavailable') + refused('no_machine') + refused('machine_unavailable'), /Check the machine in Admin|Set one up in Admin|Check it in Admin/);
    // A run that is not clear asks "did it start?" above, so the note points there, not at a list to cancel from.
    const unclear = cardRunsHTML([job({ state: 'uncertain', thread_id: null })], '', { configured: true, refusal: null, machine: { label: 'Studio' } }, true);
    assert.match(text(unclear), /Say above whether it started\./);
    assert.doesNotMatch(text(unclear), /cancel it in the list above/);
    assert.match(text(cardRunsHTML([job({ state: 'queued', thread_id: null })], '', { configured: true, refusal: null, machine: { label: 'Studio' } }, true)), /cancel it in the list above/);
  } finally { delete globalThis.document; }
  // The classic look keeps its longer sentences.
  assert.match(text(cardRunsHTML([], '', { configured: false, refusal: 'no_machine', machines: [] }, false)), /Set one up in Admin/);
  // The machine and the thread are separate items with a spaced separator, not "Studio· thread".
  const line = cardRunsHTML([job({ job: 'job_1', run: { ...ended(), status: 'started', ended_at: null } })], '', null, true, false).match(/<p class="run-line">[^]*?<\/p>/)[0];
  assert.match(line, /^<p class="run-line">Studio <span class="run-sep" aria-hidden="true">·<\/span> Thread <code class="run-thread-id"/);
});

test('a board strip needs a bot at work: working or checking need and a conn: holder; idle, expired or a person get none', () => {
  const board = { slug: 'product', name: 'Product' }, base = { version: 3, board: 'product', body: '', events: [], status: 'doing', assignee: 'conn:worker' };
  const html = card => boardView({ board, me: 'user:owner', deck: true, canRemove: true, bots: [], cards: [{ number: 1, title: 'One', ...base, ...card }] });
  const strip = card => /dk-progress/.test(html(card));
  assert.equal(strip({ need: 'working' }), true);
  assert.equal(strip({ need: 'checks' }), true);
  // The server marks a bot idle after a while without a check-in, and an expired claim: the word may still say Building, the strip does not.
  assert.equal(strip({ need: 'idle' }), false);
  assert.equal(strip({ need: 'expired' }), false);
  assert.equal(strip({ need: 'working', assignee: 'user:owner' }), false);
  assert.equal(strip({ need: 'working', status: 'review' }), false, 'In review is not a moving state');
  const label = card => html(card).match(/aria-label="(Building|Checking): ([^"]+)"/).slice(1);
  assert.deepEqual(label({ need: 'working' }), ['Building', 'a bot is working on it']);
  assert.deepEqual(label({ need: 'checks' }), ['Checking', 'checks are running']);
});

test('a board redrawn by a hash change to an open card keeps no strip: the presentation key includes the open drawer', () => {
  const app = read('app.js');
  assert.equal(app.match(/JSON\.stringify\(\[options\.bots, options\.filter, options\.sheet, queued, options\.drawer\]\)/g).length, 2, 'the unchanged-row check and the stored key agree');
});

test('merge has its own colour, apart from gold, and every phase reads on the card surface', () => {
  assert.match(css, /--dk-teal: #5fcfd4/);
  assert.match(css, /\[data-phase="teal"\] \{ --dk-c: var\(--dk-teal\); \}/);
  assert.match(deckHTML(Object.assign(pr(102), { current_step: 'merge' })), /data-phase="teal" data-step="merge"/);
  const lum = hex => { const [r, g, b] = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255).map(v => v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const contrast = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
  for (const [name, hex] of Object.entries({ blue: '#7fb2f0', violet: '#b8a2f2', pink: '#f092c4', teal: '#5fcfd4', gold: '#e0b15a' })) assert.ok(contrast(hex, '#1c2530') >= 4.5, name);
  assert.notEqual(css.match(/--dk-teal: (#[0-9a-f]+)/)[1], css.match(/--dk-gold: (#[0-9a-f]+)/)[1]);
});

test('the Pipeline numbers are set as numbers: the deck mono face with tabular figures', () => {
  assert.match(read('deck-pipeline.css'), /\.pl-stat:is\(\[data-stat="lead"\], \[data-stat="wait"\]\) b, \.pl-nowrap \{ font-family: var\(--dk-mono, var\(--mono\)\); font-variant-numeric: tabular-nums; \}/);
});
