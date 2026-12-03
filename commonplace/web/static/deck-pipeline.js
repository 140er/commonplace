// The Pipeline view (#/pipeline): how each pull request was built and shipped, as a deck of cards.
// Read-only. The server computes every number (GET /api/pipeline/prs); this file only draws them:
// the active step as a large card with earlier steps stacked behind it (deck-cards.js), and under
// "All steps and waits" one block per step with its state, times (Amsterdam time), duration and links,
// and between blocks the time spent waiting. The look is inspired by the block-and-connector canvas of
// github.com/AdamJBurns/workflows (MIT); no code or markup is taken from it.
import { escape as e } from './api.js';
import { artHTML } from './deck-art.js';
import { ZONE, clock, duration, markHTML, cardHTML, stripHTML, stackHTML, summaryHTML, startFields, snapshotFronts, settleFronts, VISIBLE_STRIPS } from './deck-cards.js';

export const TITLE = 'Pipeline';
export { ZONE, clock, duration };
export const STATE_WORDS = { pending: 'Not started', queued: 'Queued', running: 'Running', pass: 'Passed', fail: 'Failed', skipped: 'Skipped' };
export const PR_WORDS = { running: 'In progress', done: 'Deployed', failed: 'Stopped' };
const LINK_WORDS = { gate: 'Gate verdict', check: 'Check log', pr_opened: 'Pull request', merge: 'Pull request', card: 'Card' };
const mark = state => markHTML(state, 'pl-mark');

// ── Formatting: Amsterdam time, durations like "3m 12s" and "1h 04m" ──
const dayFormat = new Intl.DateTimeFormat('en-GB', { timeZone: ZONE, weekday: 'short', day: 'numeric', month: 'short' });
const moment = iso => { const t = Date.parse(iso); return Number.isFinite(t) ? new Date(t) : null; };
const stamp = iso => { const t = moment(iso); return t ? `${dayFormat.format(t)} ${clock(iso)}` : ''; };
const stepLabel = (pr, name) => pr.steps.find(step => step.step === name)?.label || name;
const timeHTML = iso => iso ? `<time datetime="${e(iso)}" title="${e(stamp(iso))} (Amsterdam time)">${clock(iso)}</time>` : '';

// ── One block ──
function linkHTML(step, pr) {
  const ref = typeof step.ref === 'string' ? step.ref : '';
  if (!ref) return '';
  if (/^https:\/\//i.test(ref)) return `<a href="${e(ref)}" target="_blank" rel="noopener noreferrer">${e(LINK_WORDS[step.step] || 'Details')}</a>`;
  if (/^#\/card\/\d+$/.test(ref)) return `<a href="${e(ref)}">${LINK_WORDS.card} #${e(ref.slice(7))}</a>`;
  return `<span class="pl-ref" title="${e(LINK_WORDS[step.step] || 'Reference')}"><code>${e(ref)}</code></span>`;
}
export function blockHTML(step, pr) {
  const slowest = pr.slowest?.step === step.step, current = pr.current_step === step.step && pr.state !== 'done';
  const attempts = step.attempts > 1 ? `<span class="pl-chip" title="${step.attempts} attempts${step.span ? `, ${duration(step.span)} in all` : ''}">Attempt ${step.attempts}</span>` : '';
  const state = step.present ? step.state : 'pending';
  const word = step.present ? STATE_WORDS[state] : 'Not started';
  const times = [];
  if (step.present) {
    if (step.start) times.push(['Start', timeHTML(step.start)]);
    if (step.end) times.push(['End', timeHTML(step.end)]);
    else if (state === 'queued' && step.queued_at) times.push(['Queued', timeHTML(step.queued_at)]);
    if (step.duration !== null && step.duration !== undefined) times.push([step.running ? 'So far' : 'Took', `<b>${duration(step.duration)}</b>`]);
  }
  const label = `${step.label}: ${word}${step.duration != null ? `, ${duration(step.duration)}` : ''}${slowest ? ', the slowest step' : ''}`;
  const link = step.present ? linkHTML(step, pr) : '';
  const detail = step.present && step.detail ? `<p class="pl-detail">${e(step.detail)}</p>` : '';
  return `<article class="pl-block" aria-label="${e(label)}"><header>${mark(state)}<h4>${e(step.label)}</h4></header><p class="pl-state"><span>${word}</span>${attempts}${slowest ? '<span class="pl-chip pl-slowest">Slowest</span>' : ''}${current ? '<span class="pl-chip pl-now">Now</span>' : ''}</p>${times.length ? `<dl class="pl-times">${times.map(([name, value]) => `<div><dt>${name}</dt><dd>${value}</dd></div>`).join('')}</dl>` : ''}${detail}${link ? `<p class="pl-links">${link}</p>` : ''}</article>`;
}

/** The connector after a block: the wait before the next step, drawn on the line. */
export function connectorHTML(next, pr) {
  const wait = next?.wait;
  if (!wait || wait.overlap || !(wait.seconds > 0)) return '<span class="pl-wire" aria-hidden="true"></span>';
  const longest = pr.longest_wait?.before === next.step && pr.longest_wait.seconds === wait.seconds;
  const words = wait.ongoing ? `Waiting ${duration(wait.seconds)} for ${stepLabel(pr, next.step)} so far` : `Waited ${duration(wait.seconds)} before ${stepLabel(pr, next.step)}`;
  const queued = wait.queued_seconds > 0 && !wait.ongoing ? `, ${duration(wait.queued_seconds)} of it queued` : '';
  return `<span class="pl-wire" data-wait="${wait.seconds}"${wait.ongoing ? ' data-ongoing="true"' : ''}${longest ? ' data-longest="true"' : ''} title="${e(words + queued)}" role="img" aria-label="${e(words + queued)}"><span class="pl-wait">${duration(wait.seconds)}</span></span>`;
}

// ── The deck: the same steps as a stack of cards ──
// Each step belongs to a phase of the colour map: building (blue), review (violet), checks (pink), merge (teal), deploy (green).
const STEP_PHASE = { card: 'blue', builder: 'blue', pr_opened: 'violet', gate: 'violet', check: 'pink', merge: 'teal', deploy_snapshot: 'green', deploy_rollback_image: 'green', deploy_smoke: 'green', deploy_health: 'green', backup_proof: 'green' };
const stepPhase = step => STEP_PHASE[step.step] || 'blue';
const stepState = step => step.present ? step.state : 'pending';
/** The one log line of a step: its recorded detail, else a plain sentence. A failed step always says why it failed. */
export function stepLog(step, pr) {
  const state = stepState(step), took = duration(step.duration);
  if (state === 'fail') return step.detail || `${step.label} failed${took ? ` after ${took}` : ''}`;
  if (step.detail) return step.detail;
  if (state === 'running') return `${step.label} is running`;
  if (state === 'queued') return 'Queued, waiting to start';
  if (state === 'pending') return step.detail || 'Waiting to start';
  if (state === 'pass') {
    const next = pr.steps[pr.steps.indexOf(step) + 1];
    return next?.wait?.ongoing ? `Waiting ${duration(next.wait.seconds)} for ${next.label}` : `${step.label} passed${took ? ` in ${took}` : ''}`;
  }
  return STATE_WORDS[state] || '';
}
// The quiet line under a step's log: where to read more (gate verdict, check log) and how long it waited before it began.
function stepMeta(step, pr) {
  const wait = step.wait, parts = [linkHTML(step, pr)];
  // When the run stopped here, say how many later steps never ran.
  const skipped = stepState(step) === 'fail' ? pr.steps.slice(pr.steps.indexOf(step) + 1).filter(next => !next.present || next.state === 'pending').length : 0;
  if (wait && !wait.overlap && wait.seconds >= 5 && stepState(step) !== 'pending') parts.push(e(wait.ongoing ? `waiting ${duration(wait.seconds)} so far` : `waited ${duration(wait.seconds)} before it`));
  if (skipped) parts.push(`${skipped} ${skipped === 1 ? 'step' : 'steps'} not run`);
  return parts.filter(Boolean).join(' · ');
}
// The steps that happened, in flow order; a step that was skipped or never started is not a card.
const happened = pr => pr.steps.filter(step => step.present && step.state !== 'skipped');
// A strip keeps what matters on one line: mark, name, link, the step's detail and its duration. The wait before the step shows only where it
// differs from the strip ahead of it (a column of "waited 10s" is noise), quietly; the clock range stays in "All steps and waits".
// (Strips overlap, so on a wide screen everything sits on the header line; on a phone the wait moves to the one-line note under it.)
const waitOf = step => step.wait && !step.wait.overlap && step.wait.seconds >= 5 ? `waited ${duration(step.wait.seconds)}` : '';
const stripOf = (step, index, list) => {
  const wait = waitOf(step), before = index > 0 ? waitOf(list[index - 1]) : '', shown = wait && wait !== before ? wait : '';
  return stripHTML({ state: stepState(step), phase: stepPhase(step), title: step.label, time: step.duration == null ? '' : `took ${duration(step.duration)}`, wait: shown, note: shown, detail: step.detail || '', link: linkHTML(step), attrs: ` data-step="${e(step.step)}"` });
};
// The headline is the lead time up to a healthy deploy; a step that began after that (the backup proof) is named so the numbers reconcile.
const afterReady = (step, lead) => lead?.to && step.start && Date.parse(step.start) >= Date.parse(lead.to) ? 'after ready' : '';
const summaryOf = (pr, steps) => {
  const lead = pr.lead || {};
  return summaryHTML({ title: PR_WORDS[pr.state] || 'Done', total: duration(lead.seconds), steps: steps.map(step => ({ title: step.label, time: duration(step.duration), note: afterReady(step, lead), state: stepState(step), href: /^https:\/\//i.test(step.ref || '') ? step.ref : '' })),
    stamp: clock(lead.to), log: lead.to ? 'Ready' : '', attrs: ' data-pl-summary' });
};
/**
 * The deck of one pull request: the active (or last) step as a large card, the steps before it as strips stacked behind
 * it (the nearest three show, older ones fade), and for a deployed pull request a summary card in front instead. A failed
 * step turns its own card red and says why in the log line.
 */
// The step a pull request is on is the front card even when it has no event yet (waiting on the merge or the deploy go):
// it shows as "Not started" in front, with the finished steps behind it.
export function frontOf(pr) {
  const steps = happened(pr), current = pr.steps.find(step => step.step === pr.current_step);
  return current && current.state !== 'skipped' ? current : steps.findLast(step => step.state === 'fail') || steps.at(-1) || null;
}
/** True while the front step really runs: only such a pull request is the one that moves. */
export const runsNow = pr => pr.state === 'running' && !!frontOf(pr) && stepState(frontOf(pr)) === 'running';
export function deckHTML(pr, { moving = true, earlier = false } = {}) {
  const steps = happened(pr);
  if (!steps.length) return '';
  const label = `Steps of pull request ${pr.pr}`, key = `${pr.repo}#${pr.pr}`;
  // A deployed pull request is its summary card alone: the steps it lists are not repeated as strips behind it.
  if (pr.state === 'done') return stackHTML({ strips: [], front: summaryOf(pr, steps), label, key });
  const active = frontOf(pr);
  const before = steps.filter(step => pr.steps.indexOf(step) < pr.steps.indexOf(active));
  const state = stepState(active), running = state === 'running';
  // The field fills only for what is done: a running step travels, a queued or not yet started one stays empty.
  const progress = running ? null : state === 'pass' || state === 'fail' ? 1 : 0;
  // A step that has not started has no field to fill; its header counts how long the pull request has waited for it.
  const waiting = state === 'pending' && active.wait?.ongoing && active.wait.seconds >= 1 ? active.wait.seconds : null;
  const front = cardHTML({
    state, phase: stepPhase(active), title: active.label, field: state !== 'pending',
    time: state === 'fail' ? ['Failed', duration(active.duration)].filter(Boolean).join(' · ') : waiting != null ? duration(waiting) : duration(active.duration),
    live: running ? active.duration ?? 0 : waiting, liveLabel: running ? 'so far' : waiting != null ? 'waiting' : '', rest: running && !moving,
    stamp: clock(active.end || active.start || active.queued_at || active.last_at), log: stepLog(active, pr),
    progress, meta: stepMeta(active, pr), body: nextHTML(active, pr), attrs: ` data-step="${e(active.step)}"`,
  });
  // Only the nearest steps stack behind the card; the older ones open in place under "N earlier steps" (like a card's earlier runs).
  const older = before.slice(0, Math.max(0, before.length - VISIBLE_STRIPS)), near = before.slice(older.length);
  const fold = older.length ? `<details class="dk-earlier"${earlier ? ' open' : ''}><summary>${older.length} earlier ${older.length === 1 ? 'step' : 'steps'}</summary><div class="dk-earlier-list">${older.map((step, index) => stripOf(step, index, older)).join('')}</div></details>` : '';
  return fold + stackHTML({ strips: near.map((step, index) => stripOf(step, index, near)), front, label, key });
}
// What is left, at a glance: the next two steps and how many more follow.
function nextHTML(active, pr) {
  if (pr.state !== 'running') return '';
  const left = pr.steps.slice(pr.steps.indexOf(active) + 1).filter(step => !step.present || step.state === 'pending');
  if (!left.length) return '';
  return `<p class="dk-meta dk-next">Next: ${e(left.slice(0, 2).map(step => step.label).join(', '))}${left.length > 2 ? ` +${left.length - 2}` : ''}</p>`;
}

// ── One pull request ──
const stat = (name, value, note = '', title = '') => `<span class="pl-stat" data-stat="${name}"${title ? ` title="${e(title)}"` : ''}><small>${{ lead: 'Lead time', slowest: 'Slowest step', wait: 'Longest wait', now: 'Now' }[name]}</small><b>${value}</b>${note ? `<i>${e(note)}</i>` : ''}</span>`;
// The review comments of a PR, from GET /api/pr-review/prs (only PRs whose card the person can
// read): one chip on the PR and a link to the card, where each comment is shown.
export function reviewChip(review) {
  const counts = review?.counts || {};
  const total = Object.values(counts).reduce((sum, n) => sum + (Number(n) || 0), 0);
  if (!review || !total) return '';
  const busy = (Number(counts.new) || 0) + (Number(counts.working) || 0);
  const words = counts.needs_you ? `${counts.needs_you} review ${counts.needs_you === 1 ? 'comment needs' : 'comments need'} you`
    : busy ? `${busy} review ${busy === 1 ? 'comment is' : 'comments are'} being answered`
    : `${total} review ${total === 1 ? 'comment' : 'comments'}, all handled`;
  const tone = counts.needs_you ? 'failed' : busy ? 'running' : 'done';
  return `<span class="pl-pill pl-reviews" data-state="${tone}" data-pl-reviews>${e(words)}</span>`;
}
const reviewLink = review => Number.isInteger(review?.card) && review.card > 0 ? `<a href="#/card/${review.card}" data-pl-review-card>Review comments on card #${review.card}</a>` : '';

export function prHTML(pr, { open = true, review = null, all = false, earlier = false, moving = true } = {}) {
  const lead = pr.lead || {}, slow = pr.slowest, wait = pr.longest_wait;
  const leadNote = lead.in_progress ? 'so far' : pr.state === 'failed' ? 'until it stopped' : lead.basis === 'first_event' ? 'from the first step' : '';
  const stats = [
    stat('lead', lead.seconds == null ? '–' : duration(lead.seconds), leadNote, lead.from ? `From ${stamp(lead.from)}${lead.to ? ` to ${stamp(lead.to)}` : ''} (Amsterdam time)` : ''),
    stat('slowest', slow ? `${e(stepLabel(pr, slow.step))} · <span class="pl-nowrap">${duration(slow.seconds)}</span>` : '–'),
    stat('wait', wait ? `${duration(wait.seconds)}` : '–', wait ? `before ${stepLabel(pr, wait.before)}${wait.ongoing ? ', still waiting' : ''}` : ''),
    pr.current_step && pr.state !== 'done' ? stat('now', e(stepLabel(pr, pr.current_step))) : '',
  ].join('');
  const flow = pr.steps.map((step, index) => `<li class="pl-cell" data-step="${e(step.step)}" data-state="${step.present ? step.state : 'pending'}"${pr.slowest?.step === step.step ? ' data-slowest="true"' : ''}>${blockHTML(step, pr)}${index < pr.steps.length - 1 ? connectorHTML(pr.steps[index + 1], pr) : ''}</li>`).join('');
  const url = `https://github.com/${pr.repo}/pull/${pr.pr}`;
  return `<details class="pl-pr" data-pr="${e(pr.repo)}#${pr.pr}" data-state="${pr.state}"${open ? ' open' : ''}><summary><span class="pl-title"><b>#${pr.pr}</b> ${e(pr.title || 'Pull request')}</span><span class="pl-pill" data-state="${pr.state}">${PR_WORDS[pr.state] || ''}</span>${reviewChip(review)}<span class="pl-stats">${stats}</span></summary><p class="pl-meta"><a href="${e(url)}" target="_blank" rel="noopener noreferrer">Pull request #${pr.pr}</a><span>${e(pr.repo)}</span>${reviewChip(review) ? reviewLink(review) : ''}</p><div class="pl-deck" data-pl-deck>${deckHTML(pr, { moving, earlier })}</div><details class="pl-all"${all ? ' open' : ''}><summary>All steps and waits</summary><ol class="pl-flow" aria-label="Steps of pull request ${pr.pr}">${flow}</ol></details></details>`;
}

// ── The page ──
export const EMPTY_COPY = { title: 'No pull requests yet', body: 'Pipeline events come from the deploy flow. Each pull request shows up here as it goes from card to merge to deploy.' };
export const emptyHTML = () => `<div class="pl-empty" role="status">${artHTML('pipeline')}<h2>${EMPTY_COPY.title}</h2><p>${EMPTY_COPY.body}</p><button type="button" class="btn" data-pl="demo">See an example</button></div>`;
export const pageHTML = ({ prs = null, demo = false, error = '', choices = new Map(), reviews = new Map() } = {}) => {
  const head = `<header class="pl-head"><div><h1>${TITLE}</h1><p>How each pull request was built and shipped, step by step, and how long it waited in between. Times are Amsterdam time.</p></div></header>`;
  const banner = demo ? '<p class="pl-demo" role="status">This is an example, not your data. <button type="button" class="btn" data-pl="live">Back to your pull requests</button></p>' : '';
  let body;
  if (error) body = `<p class="pl-error" role="alert">${e(error)} <button type="button" class="btn" data-pl="retry">Try again</button></p>`;
  else if (prs === null) body = `<p class="pl-loading" role="status">${artHTML('loading')}Loading…</p>`;
  else if (!prs.length) body = emptyHTML();
  else body = prs.map((pr, index) => prHTML(pr, { moving: pr === prs.find(runsNow), open: choices.get(`${pr.repo}#${pr.pr}`) ?? index < 3, all: choices.get(`${pr.repo}#${pr.pr}:all`) ?? false, earlier: choices.get(`${pr.repo}#${pr.pr}:earlier`) ?? false, review: demo ? null : reviews.get(`${pr.repo}#${pr.pr}`) })).join('');
  return `${head}${banner}<div class="pl-list">${body}</div>`;
};

function styles(doc) {
  if (globalThis.commonplaceAssetManifest?.styles?.includes('deck-pipeline.css')) return;
  if (!doc?.head || doc.querySelector('link[data-pipeline-style]')) return;
  const link = doc.createElement('link');
  link.rel = 'stylesheet'; link.href = new URL('./deck-pipeline.css', import.meta.url).href;
  link.setAttribute('data-pipeline-style', ''); doc.head.append(link);
}

// A poll redraws the page with new markup. The opened "N earlier steps" list is not rebuilt with it: its nodes are kept
// and only the text and attributes that changed (a time) are updated in place, so it does not replay its open animation
// and keeps its state and focus.
const KEEP_ATTRS = ['open', 'data-opening'];
function morph(was, now) {
  if (was.nodeType !== now.nodeType || was.nodeName !== now.nodeName) return false;
  if (was.nodeType !== 1) { if (was.nodeValue !== now.nodeValue) was.nodeValue = now.nodeValue; return true; }
  for (const { name, value } of [...now.attributes]) if (!KEEP_ATTRS.includes(name) && was.getAttribute(name) !== value) was.setAttribute(name, value);
  for (const { name } of [...was.attributes]) if (!KEEP_ATTRS.includes(name) && !now.hasAttribute(name)) was.removeAttribute(name);
  const kids = [...was.childNodes], next = [...now.childNodes], keyOf = node => node.dataset?.step;
  if (next.length && [...kids, ...next].every(keyOf)) {
    // Keyed steps (the strips of the list): a step that stays keeps its node and its state, a new one is added.
    const byKey = new Map(kids.map(kid => [keyOf(kid), kid]));
    was.replaceChildren(...next.map(node => { const kid = byKey.get(keyOf(node)); return kid && morph(kid, node) ? kid : node; }));
  } else if (kids.length !== next.length || kids.some((kid, index) => kid.nodeName !== next[index].nodeName)) was.replaceChildren(...next);
  else kids.forEach((kid, index) => morph(kid, next[index]));
  return true;
}
const earlierOf = root => new Map([...root.querySelectorAll('.pl-pr .dk-earlier')].map(node => [node.closest('.pl-pr').dataset.pr, node]));
function keepEarlier(root, kept) {
  for (const fresh of root.querySelectorAll('.pl-pr .dk-earlier')) {
    const was = kept.get(fresh.closest('.pl-pr').dataset.pr);
    if (was && morph(was, fresh)) fresh.replaceWith(was);
  }
}

/** Mount the screen. `?demo=1` on the page address, or the example button, draws the fixed example. */
export function mount(context) {
  const { root, api } = context, doc = root.ownerDocument || globalThis.document;
  styles(doc);
  let demo = false, prs = null, error = '', stopped = false, epoch = 0, request = null, timer = null, reviews = new Map();
  try { demo = new URLSearchParams(globalThis.location?.search || '').get('demo') === '1'; } catch { /* live data */ }
  const choices = new Map();
  root.classList.add('deck-pipeline');
  const headers = ['.head'].map(selector => root.parentElement?.querySelector(selector)).filter(Boolean).map(node => ({ node, hidden: node.hidden }));
  for (const { node } of headers) node.hidden = true;
  let drawn = '', stopMotion = () => {};
  const paint = () => {
    if (stopped) return;
    const html = pageHTML({ prs, demo, error, choices, reviews });
    if (html === drawn) return;
    const top = root.scrollTop, fronts = snapshotFronts(root), kept = earlierOf(root);
    const focused = [...kept.values()].some(node => node.contains(doc?.activeElement)) ? doc.activeElement : null;
    stopMotion();
    root.innerHTML = drawn = html;
    keepEarlier(root, kept);
    if (focused?.isConnected && doc.activeElement !== focused) focused.focus({ preventScroll: true });
    root.scrollTop = top;
    stopMotion = startFields(root);
    settleFronts(root, fronts);
  };
  async function load() {
    const mine = ++epoch;
    request?.abort(); request = new AbortController();
    try {
      // The review counts are extra: a failure there never hides the pipeline itself.
      const [answer, review] = await Promise.all([
        api(`/api/pipeline/prs?limit=20${demo ? '&demo=1' : ''}`, { signal: request.signal, timeoutMs: 10000 }),
        demo ? null : api('/api/pr-review/prs?limit=100', { signal: request.signal, timeoutMs: 10000 }).catch(() => null),
      ]);
      if (stopped || mine !== epoch) return;
      prs = Array.isArray(answer?.prs) ? answer.prs : []; error = '';
      if (Array.isArray(review?.prs)) reviews = new Map(review.prs.map(item => [`${item.repo}#${item.pr}`, item]));
    } catch (failure) {
      if (stopped || mine !== epoch || failure?.name === 'AbortError') return;
      error = failure?.status === 403 ? 'You cannot see the pipeline in this workspace.' : 'The pipeline could not be loaded.';
    }
    paint();
  }
  const onToggle = event => {
    const target = event.target, sub = ['all', 'earlier'].find(name => target?.classList?.contains(name === 'all' ? 'pl-all' : 'dk-earlier'));
    const owner = sub ? target.closest?.('.pl-pr') : null;
    const key = sub ? owner?.dataset?.pr && `${owner.dataset.pr}:${sub}` : target?.dataset?.pr;
    if (!key || target.isConnected === false) return;
    // The open animation belongs to the person's own click: a list that is drawn open by a refresh does not play it.
    if (sub === 'earlier' && target.open && choices.get(key) !== true) {
      target.dataset.opening = '';
      target.addEventListener('animationend', () => target.removeAttribute('data-opening'), { once: true });
    }
    choices.set(key, target.open);
  };
  const onClick = event => {
    const action = event.target?.closest?.('[data-pl]')?.dataset.pl;
    if (!action) return;
    if (action === 'demo' || action === 'live') { demo = action === 'demo'; prs = null; error = ''; choices.clear(); paint(); void load(); }
    if (action === 'retry') { error = ''; prs = null; paint(); void load(); }
  };
  root.addEventListener('toggle', onToggle, true);
  root.addEventListener('click', onClick);
  paint(); void load();
  // Open work keeps counting, so the page reads again now and then while it is shown.
  timer = globalThis.setInterval?.(() => { if (!demo && !doc?.hidden) void load(); }, 15000);
  return {
    refresh() { void load(); },
    stop() {
      stopped = true; epoch++; request?.abort(); globalThis.clearInterval?.(timer); stopMotion();
      root.removeEventListener('toggle', onToggle, true); root.removeEventListener('click', onClick);
      root.classList.remove('deck-pipeline'); root.innerHTML = '';
      for (const { node, hidden } of headers) node.hidden = hidden;
    },
  };
}
