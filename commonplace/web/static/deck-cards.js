// Deck cards: the shared pieces of the Deck look for work that is moving. Pipeline steps, a card's runs
// and the board's progress strips all draw with these: a large card for the active item (status mark,
// title, a live duration, an abstract progress field and one monospace log line), a header strip for each
// finished item stacked behind it, and a summary card that lists every step with its duration.
// Everything here is a pure string builder except startFields, which animates the progress fields and the
// live durations of whatever was just drawn. The caller passes only data the client already has.
import { escape as e } from './api.js';

export const ZONE = 'Europe/Amsterdam';
// Blue, violet, pink, gold and green are the phases of work; red is an error. The colours live in deck-cards.css.
export const PHASES = ['blue', 'violet', 'pink', 'gold', 'green'];

// ── Formatting: Amsterdam time, durations like "3m 12s" and "1h 04m" ──
const clockFormat = new Intl.DateTimeFormat('en-GB', { timeZone: ZONE, hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' });
const two = n => String(n).padStart(2, '0');
/** HH:MM:SS in Amsterdam time ('' when the value is not a time). */
export const clock = iso => { const t = Date.parse(iso); return Number.isFinite(t) ? clockFormat.format(new Date(t)) : ''; };
/** 45s, 3m 12s, 1h 04m, 1d 02h. Not a number gives ''. */
export function duration(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return '';
  const s = Math.floor(seconds);
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${two(s % 60)}s`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ${two(Math.floor(s % 3600 / 60))}m`;
  return `${Math.floor(s / 86400)}d ${two(Math.floor(s % 86400 / 3600))}h`;
}

// ── Status marks ──
const marks = {
  pass: '<path d="m4.5 8.5 2.5 2.5 4.5-5.5"/>',
  fail: '<path d="m5 5 6 6m0-6-6 6"/>',
  running: '<circle cx="8" cy="8" r="2" fill="currentColor" stroke="none"/>',
  queued: '<path d="M8 4.5V8l2.5 1.5"/>',
  skipped: '<path d="M5 8h6"/>',
  leased: '<path d="M5 8h5.2M8.2 5.6 10.6 8l-2.4 2.4"/>',
  starting: '<path d="M6.6 5.4v5.2L10.8 8z"/>',
  unclear: '<path d="M6.3 6.4a1.7 1.7 0 1 1 2.5 1.5c-.6.4-.8.8-.8 1.4"/><circle cx="8" cy="11.3" r=".7" fill="currentColor" stroke="none"/>',
  pending: '',
};
/** The round status icon; `cls` is the class the screen styles it with (a running mark pulses its centre). */
export const markHTML = (state, cls = 'dk-mark') => `<svg class="${cls}" data-state="${state}" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="8" cy="8" r="6.5"${state === 'pending' ? ' stroke-dasharray="2 2.4"' : ''}/>${marks[state] ?? ''}</svg>`;

// ── Pieces ──
const phaseAttr = phase => phase ? ` data-phase="${e(phase)}"` : '';
/** The time at the right of a header. A running item passes `live` (seconds so far) and the clock keeps counting. */
const timeHTML = (text, live, label = '', suffix = '') => live != null ? `<span class="dk-time">${label ? `<span class="dk-so-far">${e(label)} </span>` : ''}<span data-dk-live="${Math.max(0, Math.floor(live))}">${e(text || '')}</span>${suffix ? `<span class="dk-so-far"> ${e(suffix)}</span>` : ''}</span>` : text ? `<span class="dk-time">${e(text)}</span>` : '';
/**
 * The progress field: a grid of dots in the phase colour. `live` fields move (a calm wave); the others are
 * drawn once. `progress` (0 to 1) fills the grid up to that point; without it a live field travels along.
 */
export const fieldHTML = ({ phase = '', state = 'running', live = state === 'running', progress = null, slim = false, seed = 0 } = {}) => `<div class="dk-field${slim ? ' dk-field-slim' : ''}"${phaseAttr(phase)} data-state="${e(state)}" data-live="${live}"${seed ? ` data-seed="${Math.floor(seed)}"` : ''}${progress != null ? ` data-progress="${Math.min(1, Math.max(0, progress)).toFixed(3)}"` : ''} aria-hidden="true"><canvas></canvas></div>`;
const logHTML = (stamp, text) => text ? `<p class="dk-log">${stamp ? `<time>${e(stamp)}</time> ` : ''}<span>${e(text)}</span></p>` : '';

/**
 * The large card of the active item. `meta` is one quiet line under the log (links, a wait), `body` is more markup;
 * both are already escaped.
 * `attrs` is extra attributes for the root. A `rest` card does not move: its mark holds still and its field rests (the clock still counts).
 * `liveLabel` names the counting time ("so far").
 */
export function cardHTML({ state = 'running', phase = '', title, time = '', live = null, liveLabel = '', liveSuffix = '', rest = false, stamp = '', log = '', field = true, progress = null, meta = '', body = '', attrs = '', label = '' }) {
  const words = label || `${title}${time ? `, ${time}` : ''}`;
  return `<article class="dk-card" data-state="${e(state)}"${phaseAttr(phase)}${rest ? ' data-rest' : ''}${attrs} aria-label="${e(words)}"><header class="dk-head">${markHTML(state)}<h4>${e(title)}</h4>${timeHTML(time, live, liveLabel, liveSuffix)}</header>${field ? fieldHTML({ phase, state, progress, live: rest ? false : state === 'running' }) : ''}${logHTML(stamp, log)}${meta ? `<p class="dk-meta">${meta}</p>` : ''}${body}</article>`;
}
/** The header strip of a finished item. With a `body` it opens to show it; without one it is plain. */
export function stripHTML({ state = 'pass', phase = '', title, time = '', wait = '', range = '', link = '', detail = '', ran = '', cost = '', note = '', noteHTML = '', quiet = false, threadHTML = '', phoneNote = '', body = '', open = false, attrs = '' }) {
  // `range` is the muted start-end clock of the item (hidden on a phone, where the header has no room for it).
  const head = `${markHTML(state)}<h4>${e(title)}</h4>${link ? `<span class="dk-link">${link}</span>` : ''}${detail ? `<span class="dk-detail">${e(detail)}</span>` : ''}${wait ? `<span class="dk-wait">${e(wait)}</span>` : ''}${range ? `<span class="dk-range">${e(range)}</span>` : ''}${ran ? `<span class="dk-ran">${e(ran)}</span>` : ''}${cost ? `<span class="dk-cost">${e(cost)}</span>` : ''}${timeHTML(time)}`;
  // A `note` is one truncated line under the header, so the reason shows without opening the strip.
  // `phoneNote` is the same facts for a phone, where the header has no room for them ("ran 3m 41s · 0.32 USD").
  const line = (noteHTML || note ? `<p class="dk-note${quiet ? ' dk-quiet' : ''}">${noteHTML || e(note)}</p>` : '') + (threadHTML ? `<p class="dk-note dk-thread">${threadHTML}</p>` : '') + (phoneNote ? `<p class="dk-note dk-phone">${e(phoneNote)}</p>` : '');
  return body ? `<details class="dk-strip" data-state="${e(state)}"${phaseAttr(phase)}${open ? ' open' : ''}${attrs}><summary><span class="dk-head">${head}</span>${line}</summary><div class="dk-strip-body">${body}</div></details>`
    : `<div class="dk-strip" data-state="${e(state)}"${phaseAttr(phase)}${attrs}><div class="dk-head">${head}</div>${line}</div>`;
}
/** How many finished items show behind the active card. Older ones fade out. */
export const VISIBLE_STRIPS = 3;
/**
 * The stack: finished items (oldest first) behind the active card or summary. The nearest three show,
 * each a little narrower and fainter than the one in front; older ones fade out (`data-fade`) and take no room.
 */
export function stackHTML({ strips = [], front = '', label = '', key = '' }) {
  const rows = strips.map((strip, index) => {
    const depth = strips.length - index;
    return `<div class="dk-layer" data-depth="${Math.min(depth, VISIBLE_STRIPS + 1)}"${depth > VISIBLE_STRIPS ? ' data-fade="out" aria-hidden="true"' : ''}>${strip}</div>`;
  }).join('');
  return `<div class="dk-stack"${key ? ` data-key="${e(key)}"` : ''}${label ? ` role="group" aria-label="${e(label)}"` : ''}>${rows}<div class="dk-front">${front}</div></div>`;
}
/**
 * The summary card: every step with its duration, and the total. `steps` are `{ title, time, state, href }`;
 * a step with an https `href` is a link.
 */
export function summaryHTML({ state = 'pass', phase = 'green', title, total = '', steps = [], stamp = '', log = '', attrs = '' }) {
  const chip = step => {
    const name = /^https:\/\//i.test(step.href || '') ? `<a href="${e(step.href)}" target="_blank" rel="noopener noreferrer">${e(step.title)}</a>` : `<span>${e(step.title)}</span>`;
    return `<li data-state="${e(step.state || 'pass')}"><span>${name}${step.note ? ` <small>${e(step.note)}</small>` : ''}</span>${step.time ? ` <b>${e(step.time)}</b>` : ''}</li>`;
  };
  return `<article class="dk-card dk-summary" data-state="${e(state)}"${phaseAttr(phase)}${attrs} aria-label="${e(`${title}${total ? `, ${total}` : ''}`)}"><header class="dk-head">${markHTML(state)}<h4>${e(title)}</h4>${timeHTML(total)}</header>${steps.length ? `<ul class="dk-steps">${steps.map(chip).join('')}</ul>` : ''}${logHTML(stamp, log)}</article>`;
}
/** A compact progress strip: a slim field with the phase word beside it. Used on board cards and in the drawer. */
export const progressHTML = ({ phase, label, state = 'running', progress = null, live = state === 'running', seed = 0 }) => `<div class="dk-progress"${phaseAttr(phase)} role="img" aria-label="${e(label)}">${fieldHTML({ phase, state, progress, live, slim: true, seed })}</div>`;

// ── Motion: the progress fields and the live durations ──
const STEP = 7, SLIM_STEP = 4;
// A small stable hash so the same dot always gets the same particle behaviour.
const hash = n => { const x = Math.sin(n * 127.1 + 311.7) * 43758.5453; return x - Math.floor(x); };
function drawField(canvas, time, reduced) {
  const field = canvas.parentElement, win = canvas.ownerDocument.defaultView;
  const t = time + (Number(field.dataset.seed) || 0) * 1.7;  // each seeded field starts at its own point of the wave
  const width = Math.round(field.clientWidth), height = Math.round(field.clientHeight);
  if (!width || !height) return false;
  const ratio = Math.min(2, win.devicePixelRatio || 1);
  if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) { canvas.width = Math.round(width * ratio); canvas.height = Math.round(height * ratio); }
  const context = canvas.getContext('2d');
  if (!context) return false;
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  context.clearRect(0, 0, width, height);
  const colour = win.getComputedStyle(field).getPropertyValue('--dk-c').trim() || '#9bbbe0';
  const slim = field.classList.contains('dk-field-slim'), step = slim ? SLIM_STEP : STEP;
  const cols = Math.floor(width / step), rows = Math.floor(height / step);
  const left = (width - cols * step) / 2 + step / 2, top = (height - rows * step) / 2 + step / 2;
  const state = field.dataset.state, live = field.dataset.live === 'true' && !reduced;
  const progress = field.dataset.progress === undefined ? null : Number(field.dataset.progress);
  // The edge of the filled part: the stated progress, a band that travels along, or the whole field for a finished item.
  // Only a live field has a band that travels. A running field at rest, and one that has not started (queued, pending, or a
  // stated progress of 0), is an even row of faint dots: no band, because no progress is known.
  const resting = state === 'running' && progress === null && !live;
  const empty = resting || ['queued', 'leased', 'starting', 'pending', 'unclear'].includes(state) || progress === 0;
  const edge = state === 'running' && progress === null ? ((t * 0.11) % 1.25) - 0.1 : progress ?? 1;
  // A slim strip is only drawn while it moves (the board shows none at rest); nothing to paint for an empty one.
  if (slim && empty) return true;
  context.fillStyle = colour;
  for (let c = 0; c < cols; c++) {
    const x = c / Math.max(1, cols - 1);
    for (let r = 0; r < rows; r++) {
      const seed = c * 53 + r * 17;
      const wave = live ? 0.5 + 0.5 * Math.sin(c * 0.32 - t * 2.1 + r * 0.55) : 0.55;
      let alpha = slim ? 0.3 : 0.22, radius = slim ? 1.2 : 0.8, lift = 0;
      if (state === 'running' && progress === null && !resting) {
        const near = Math.exp(-(((x - edge) / 0.16) ** 2));
        alpha += near * (0.25 + 0.6 * wave); radius += near * 0.5; lift = live ? Math.sin(c * 0.3 - t * 2.1) * near * 1.4 : 0;
      } else if (!empty && x <= edge) {
        alpha += state === 'fail' ? (hash(seed) > 0.45 ? 0.6 : 0.12) : 0.25 + 0.5 * wave;
        radius += state === 'fail' ? 0.2 : 0.35; lift = live ? Math.sin(c * 0.3 - t * 2.1) * 0.9 : 0;
      } else if (live && hash(seed) > 0.965) {
        alpha = 0.55; lift = Math.sin(t * 1.3 + seed) * 1.6;
      }
      context.globalAlpha = Math.min(0.95, alpha);
      context.beginPath(); context.arc(left + c * step, top + r * step + lift, radius, 0, Math.PI * 2); context.fill();
    }
  }
  context.globalAlpha = 1;
  return true;
}
/**
 * Start the motion of everything drawn inside `root`: the live fields move and the live durations count up.
 * With reduced motion every field is drawn once as still dots. Returns the function that stops it; the loop also
 * ends by itself when `root` leaves the page. Call it again after every redraw of `root`.
 */
export function startFields(root) {
  if (typeof root?.querySelectorAll !== 'function') return () => {};
  const fields = [...root.querySelectorAll('.dk-field canvas')], clocks = [...root.querySelectorAll('[data-dk-live]')];
  if (!fields.length && !clocks.length) return () => {};
  const win = root.ownerDocument?.defaultView || globalThis;
  const reduced = !!win.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;
  const begun = Date.now();
  let stopped = false, frame = 0, timer = null, observer = null;
  const stop = () => { stopped = true; if (frame) win.cancelAnimationFrame?.(frame); if (timer) win.clearInterval(timer); observer?.disconnect(); };
  const tickClocks = () => {
    if (root.isConnected === false) return stop();
    const seconds = (Date.now() - begun) / 1000;
    for (const node of clocks) node.textContent = duration(Number(node.dataset.dkLive) + seconds);
  };
  // Only a live field is redrawn every frame; the rest are drawn once (and again when their box changes).
  const moving = reduced ? [] : fields.filter(canvas => canvas.parentElement.dataset.live === 'true');
  const draw = time => { for (const canvas of fields) drawField(canvas, (time ?? 0) / 1000, reduced); };
  const loop = time => {
    if (stopped) return;
    if (root.isConnected === false) return stop();
    for (const canvas of moving) drawField(canvas, (time ?? 0) / 1000, reduced);
    frame = win.requestAnimationFrame(loop);
  };
  if (clocks.length) { tickClocks(); timer = win.setInterval(tickClocks, 1000); }
  if (fields.length) {
    draw(0);
    if (moving.length && typeof win.requestAnimationFrame === 'function') frame = win.requestAnimationFrame(loop);
    // A still field redraws when its box changes (a closed section opening, the window resizing).
    if (typeof win.ResizeObserver === 'function') { observer = new win.ResizeObserver(() => { if (!stopped) for (const canvas of fields) if (!moving.includes(canvas)) drawField(canvas, 0, reduced); }); for (const canvas of fields) observer.observe(canvas.parentElement); }
  }
  return stop;
}

// ── Motion: a finished step slides into the stack ──
// A screen redraws its deck with new markup, so the card that just finished is gone and a strip stands where it ends up.
// Before the redraw `snapshotFronts` notes where each keyed stack's front card is; after it `settleFronts` slides the
// strip of the step that was in front from there into its place (a spring of 360 ms). Reduced motion skips it.
export function snapshotFronts(root) {
  const before = new Map();
  if (typeof root?.querySelectorAll !== 'function') return before;
  for (const stack of root.querySelectorAll('.dk-stack[data-key]')) {
    const card = stack.querySelector('.dk-front .dk-card[data-step]'), rect = card?.getBoundingClientRect();
    if (card && rect?.width) before.set(stack.dataset.key, { step: card.dataset.step, rect });
  }
  return before;
}
export function settleFronts(root, before) {
  if (typeof root?.querySelectorAll !== 'function' || !before?.size) return 0;
  const win = root.ownerDocument?.defaultView || globalThis;
  if (win.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches) return 0;
  let moved = 0;
  for (const stack of root.querySelectorAll('.dk-stack[data-key]')) {
    const was = before.get(stack.dataset.key);
    const strip = was && [...stack.querySelectorAll('.dk-layer[data-depth="1"] .dk-strip')].find(item => item.dataset.step === was.step);
    if (!strip || typeof strip.animate !== 'function' || stack.querySelector('.dk-front .dk-card')?.dataset.step === was.step) continue;
    const now = strip.getBoundingClientRect();
    if (!now.width) continue;
    strip.animate([
      { transform: `translate(${was.rect.left - now.left}px, ${was.rect.top - now.top}px) scale(${was.rect.width / now.width}, ${Math.min(2.4, was.rect.height / now.height)})`, transformOrigin: 'top left', opacity: 0.6 },
      { transform: 'none', transformOrigin: 'top left', opacity: 1 },
    ], { duration: 360, easing: 'cubic-bezier(.34, 1.4, .64, 1)' });
    moved++;
  }
  return moved;
}
