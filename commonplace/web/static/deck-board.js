// Deck Board presentation. Card mutations, drag/drop and drawer lifecycle stay in the shell.
import { releaseActions, seatActions } from './head-actions.js';
import { snoozedLine } from './card-controls.js';
import { segHTML } from './seg.js';
import { escape as e, actor } from './api.js';
import { inNeedsQueue, needsMeCount, currentNeeds, hideReferences } from './needs-me.js';
import { artHTML } from './deck-art.js';
import { progressHTML, startFields } from './deck-cards.js';

// What the card itself says: the server flagged it for this person. Used only while no owner queue is loaded.
const awaitsYou = (card, me) => card.status !== 'done' && (card.need === 'you' ||
  (card.awaiting_release === true && card.can_approve === true) ||
  (card.status === 'review' && !!card.ask && !!me && card.ask_to === me && card.review_kind !== 'completion'));
// "Needs you" means the owner queue lists the card, the same list Today, Home and the badges count.
export const needsOwner = (card, me, needs) => card.status !== 'done' && (inNeedsQueue(card, needs) ?? awaitsYou(card, me));
// `needs` is the owner queue to group by; pass null to read only what the card itself says (a server answer).
export function stateWord(card, me, needs) {
  if (card.status === 'done') return 'Live';
  if (needsOwner(card, me, needs)) return 'Needs you';
  if (card.need === 'checks' || card.checks === 'pending') return 'Checking';
  if (card.status === 'review') return 'In review';
  if (card.status === 'doing' || card.need === 'working') return 'Building';
  return card.snoozed ? 'On hold' : 'Ready';
}
// The phase colour of a state word (the Deck cards colour map). Building and Checking are the states where work is moving:
// those also get a slim progress strip. A state with no colour (Ready, On hold) shows none.
const STATE_PHASE = { Building: 'blue', Checking: 'pink', 'In review': 'violet', 'Needs you': 'gold', Live: 'green' };
const phaseAttr = word => STATE_PHASE[word] ? ` data-phase="${STATE_PHASE[word]}"` : '';
// A strip is drawn only on a card a bot is working on now: the server says it works (need "working", the Building word) or that its
// checks run (need "checks", the Checking word) and the holder is a bot (a conn: ref). A card whose need is idle (no check-in for a
// while) or expired gets none, and never by list position. Each strip starts at its own point of the wave, so several do not sweep in
// step. With a card open (any #/card/N route) nothing on the board moves behind it; the state word carries the state.
const STRIP_LABELS = { Building: 'a bot is working on it', Checking: 'checks are running' };
const botWorks = (card, word) => /^conn:/.test(card.assignee || '') && ((word === 'Building' && card.need === 'working') || (word === 'Checking' && card.need === 'checks'));
const stateProgress = (word, seed = 0) => progressHTML({ phase: STATE_PHASE[word], label: `${word}: ${STRIP_LABELS[word]}`, seed });
// The state line of the card drawer: a coloured dot, the state word and the stored status. The drawer has no strip of its own: what
// moves there is the running card in its Runs, so the view never has two moving things.
export function stateLine(card, me, reserved = '') {
  const word = stateWord(card, me), tone = needsOwner(card, me) ? 'waiting' : card.status === 'done' ? 'live' : 'idle';
  return `<div class="deck-card-state"><i class="deck-board-dot ${tone}"${phaseAttr(word)} aria-hidden="true"></i>${e(word)}<span aria-hidden="true"> · </span><span data-card-status>${e(STATUS_NAMES[card.status] || card.status)}</span>${reserved}</div>`;
}

// Display copy only: stored text and action values are never changed.
const REFERENCE = /(?:\bPR\s*)?(?<!&)#\d+\b/gi;
function copy(value, references) {
  return hideReferences(value, /\bEvidence\s*:[^\n]*/gi, /(?:~\/|\/(?:home|Users|tmp|var|work)\/|[A-Z]:\\)[^\s<>]*/g, ...(references ? [REFERENCE] : []),
    /\b(?:Sonnet|Opus|Haiku|GPT|Claude)[ -]?\d+(?:\.\d+)*(?:[- ](?:high|low|medium))?\b/gi).replace(/\n{3,}/g, '\n\n').trim();
}
export const boardCopy = value => copy(value, true);
// A card title is the person's own words: a "#599" they typed stays visible (only paths and model names are hidden).
export const cardTitle = value => copy(value, false);
export function cardBot(card, { board = {}, bots = [] } = {}) {
  return bots.find(bot => bot.id === card.bot_id) || bots.find(bot => bot.board === (card.board || board.slug)) || null;
}
const botName = (card, options) => boardCopy(cardBot(card, options)?.name || card.bot?.name || '') || 'No bot assigned';
const avatar = name => `<span class="deck-board-avatar" aria-hidden="true">${e(Array.from(name)[0] || '?')}</span>`;
const dot = tone => `<i class="deck-board-dot ${tone}" aria-hidden="true"></i>`;
// The five statuses a card is stored with, named the way the tools and the status select name them.
export const STATUS_NAMES = { backlog: 'Backlog', todo: 'Todo', doing: 'Doing', review: 'Review', done: 'Done' };
export const boardGroup = (card, me, needs) => needsOwner(card, me, needs) ? 'todo' : card.status === 'done' ? 'done' : card.status === 'review' ? 'review' : 'doing';
// An empty column says what lands in it, so an empty board explains itself.
export const EMPTY_COLUMN = { todo: 'Nothing waits on you. Questions and approvals land here.', doing: 'No card is being worked on.', review: 'Nothing is waiting for review.', done: 'Nothing shipped yet.' };
const columns = [['todo', 'Waiting on you', 'waiting'], ['doing', 'Active', 'busy'], ['review', 'In review', 'idle'], ['done', 'Shipped', 'live']];
const reservedLine = card => card.reserved_for ? `<p class="card-reserved" data-reserved-for>Reserved for ${e(card.reserved_for)}</p>` : '';
function cardHTML(card, options, first) {
  const selected = options.selected === card.number, name = botName(card, options), word = stateWord(card, options.me);
  return `<article class="card${needsOwner(card, options.me) ? ' is-you' : ''}${selected ? ' is-selected' : ''}"${phaseAttr(word)} data-card="${e(card.number)}" data-key="${e(card.number)}" draggable="true" tabindex="${first || selected ? 0 : -1}" aria-label="${e(cardTitle(card.title))}"${selected ? ' aria-current="true"' : ''}><div class="card-top"></div><h3><a href="#/card/${e(card.number)}" tabindex="-1">${e(cardTitle(card.title))}</a></h3><div class="card-meta">${avatar(name)}<span class="deck-board-bot">${e(name)}</span><span aria-hidden="true">·</span><span data-card-state>${e(word)}</span>${word === 'In review' ? '' : `<span aria-hidden="true">·</span><span data-card-status>${e(STATUS_NAMES[card.status] || card.status)}</span>`}</div>${!options.drawer && botWorks(card, word) ? stateProgress(word, card.number) : ''}${reservedLine(card)}${snoozedLine(card)}</article>`;
}
// Just after Add card: say which column holds the new card and the state the server gave it (the Deck has no
// Todo column), read from the card itself so a queue that has not caught up cannot name another place; else the usual intro.
export const addedNotice = (card, me) => `Added “${cardTitle(card.title)}” to ${columns.find(([status]) => status === boardGroup(card, me, null))[1]} (${stateWord(card, me, null)}).`;
function boardNotice(cards, columns, { added, me, board }) {
  const card = added == null ? null : cards.find(item => item.number === added);
  return card ? `<p class="deck-board-intro" role="status" data-board-added>${e(addedNotice(card, me))}</p>` : (board?.name ? `<p class="deck-board-intro"><b class="deck-board-name">${e(board.name)}</b><a class="deck-board-switch" href="#/boards" aria-label="Switch project">Switch project<svg class="i" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m4 6 4 4 4-4"/></svg></a></p>` : '<p class="deck-board-intro">Every card follows its change from idea to live.</p>');
}
export function deckBoardView({ cards = [], filter = 'all', form = '', sheet = true, column = '', steps = '', ...options }) {

  const backlog = cards.filter(card => card.status === 'backlog' && !needsOwner(card, options.me));
  const count = status => cards.filter(card => (card.status !== 'backlog' || needsOwner(card, options.me)) && boardGroup(card, options.me) === status).length;
  // The Needs you column counts this project; Today counts every project. When they differ, say so in words.
  const queued = currentNeeds(), everywhere = queued ? needsMeCount(queued) : null;
  // A phone shows one column: without an explicit choice, open the first one that has cards rather than an empty Needs you.
  if (!column) column = columns.map(([status]) => status).find(status => count(status) > 0) || 'todo';
  const here = count('todo'), elsewhere = everywhere == null ? 0 : everywhere - here;
  const note = everywhere != null && everywhere !== here ? `<p class="deck-board-needs-note" data-needs-note>${!here ? `${elsewhere} ${elsewhere === 1 ? 'card' : 'cards'} in other projects ${elsewhere === 1 ? 'needs' : 'need'} you.` : `${here} here and ${elsewhere} in other projects need you.`}</p>` : '';
  const columnHTML = columns.map(([status, name, tone]) => {
    const list = cards.filter(card => (!filter.startsWith('state:') || filter === `state:${status}`) && (card.status !== 'backlog' || needsOwner(card, options.me)) && boardGroup(card, options.me) === status);
    return `<section class="col" id="col-${status}" data-status="${status}" data-active="${column === status}" aria-label="${name}"><div class="col-h">${dot(status === 'todo' && !list.length ? 'idle' : tone)}<h2>${name}</h2><span class="n">${count(status)}</span></div><div class="cards">${status === 'todo' && !sheet ? form : ''}${list.map((card, i) => cardHTML(card, options, i === 0)).join('') || `<p class="empty-col">${artHTML('column')}${EMPTY_COLUMN[status]}</p>`}</div></section>`;
  }).join('');
  const stateFilters = [['all','All'], ...columns.map(([status,name]) => [`state:${status}`,name])];
  const add = '<button class="btn deck-board-add" data-action="new-card">Add card</button>';
  const menu = `<details class="deck-board-menu"><summary aria-label="Board options">…</summary><div>${[['mine','Mine'],['agents','Agents'],['blocked','Blocked']].map(([key,label]) => `<button data-board-filter="${key}" aria-pressed="${filter === key}">${label}</button>`).join('')}<button data-action="coordinator" data-board="${e(options.board?.slug)}">Settings</button><a href="#/board/${e(options.board?.slug)}/chat">New thread</a></div></details>`;
  return `<div class="workbench-board deck-board"><header class="deck-board-heading"><div class="deck-board-title"><div class="deck-board-title-row"><h1>Board</h1><div class="deck-board-phone-actions">${add}${menu}</div></div>${boardNotice(cards, columns, options)}${note}</div><div class="board-tools">${segHTML({ label: 'Filter cards', attr: 'data-board-filter', current: filter, className: 'deck-board-filters', items: stateFilters.map(([key,label]) => [key, `${label} <span>${key === 'all' ? columns.reduce((sum,[status]) => sum + count(status),0) : count(key.slice(6))}</span>`]) })}${add}${menu}</div></header><div class="deck-board-phone-tools"><nav class="deck-board-states" aria-label="Board states">${columns.map(([status,name]) => `<button data-board-column="${status}" aria-controls="col-${status}" aria-pressed="${column === status}">${name} <span>${count(status)}</span></button>`).join('')}</nav></div>${steps}<div class="board" role="region" aria-label="Board" tabindex="0">${columnHTML}</div>${backlog.length ? `<details class="backlog"><summary>Backlog</summary><div class="cards">${backlog.map((card,i) => cardHTML(card, options, i === 0)).join('')}</div></details>` : ''}${sheet ? form : ''}</div>`;
}
const stepWords = {claim:['Work','Started'],pr:['Builder','Pushed'],approve:['Review gate','Approved'],done:['Work','Finished'],handoff:['Handoff','Sent']};
export function drawerSummary(card, options = {}) {
  const name = botName(card, options), bot = cardBot(card, options);
  const coworker = card.coworker?.name || options.people?.[card.assignee] || (card.assignee ? actor(card.assignee) : '—');
  const version = card.callstack?.head || card.head_sha || card.version;
  const steps = (card.events || []).filter(ev => stepWords[ev.kind]).map(ev => stepWords[ev.kind]);
  if (card.checks) steps.push(['Checks', {pass:'Passed',passed:'Passed',success:'Passed',pending:'Running',fail:'Failed',failure:'Failed'}[card.checks] || 'Not reported']);
  const stage = typeof card.stage === 'string' ? boardCopy(card.stage) : card.awaiting_release ? 'Release' : 'Change';
  const stateTone = state => /^(Pushed|Approved|Passed|Finished)$/.test(state) ? 'live' : state === 'Needs you' ? 'waiting' : 'idle';
  return `<section class="deck-card-summary" aria-label="Summary"><h3 class="sr">Summary</h3><p>${e(boardCopy(card.summary || card.body)) || 'No summary recorded.'}</p></section><dl class="deck-card-facts"><dt>Bot</dt><dd>${avatar(name)}${bot ? `<a href="#/bots/${e(encodeURIComponent(bot.id))}">${e(name)}</a>` : e(name)}</dd><dt>Assigned to</dt><dd>${e(boardCopy(coworker))}</dd>${version != null ? `<dt>Version</dt><dd><code>${e(version)}</code></dd>` : ''}</dl>${steps.length ? `<section class="deck-card-progress" aria-label="Progress"><h3>Progress</h3><ol><li class="current"><span>${e(stage)}</span><span class="${stateTone(stateWord(card, options.me))}">${e(stateWord(card, options.me))}</span></li>${steps.map(([label,state]) => `<li class="child"><span>${label}</span><span class="${stateTone(state)}">${state}</span></li>`).join('')}</ol></section>` : ''}`;
}
export function drawerActions(card, me) {
  const reply = '<button class="btn ghost" data-deck-reply-toggle aria-expanded="false" aria-controls="deck-card-reply">Reply</button>';
  const move = `<button class="btn" data-action="card-menu" data-card="${e(card.number)}" aria-haspopup="dialog">Move to…</button>`;
  if (!needsOwner(card, me) && !awaitsYou(card, me)) return `<div class="deck-card-actions">${move}${reply}</div>`;
  const choices = card.ask_to === me ? card.ask_options || [] : [];
  const affirmative = choices.find(choice => /^(approve|accept|yes|ship|go ahead)(?:\b|$)/i.test(choice));
  const hold = choices.find(choice => /^(hold|wait|later)(?:\b|$)/i.test(choice));
  const decision = (choice, label, primary = false) => `<button class="btn${primary ? ' primary' : ''}" data-action="decide" data-card="${e(card.number)}" data-choice="${e(choice)}">${label}</button>`;
  const approve = card.awaiting_release && card.can_approve ? '' : affirmative ? decision(affirmative,'Approve',true) : !card.awaiting_release && ((card.actions || []).includes('approve') || card.proposal_status === 'pending') ? `<button class="btn primary" data-action="need-approve" data-card="${e(card.number)}" data-version="${e(card.version)}">Approve</button>` : '';
  // Without a server-provided Hold choice, leave this decision waiting and close the sheet.
  return `<div class="deck-card-actions" data-version="${e(card.version)}">${approve}${card.awaiting_release && card.can_approve ? '' : hold ? decision(hold,'Hold') : '<button class="btn" data-action="close-panel" title="Keep this waiting for your decision">Hold</button>'}${move}${reply}</div>`;
}
// Clean only text nodes. Links, IDs, exact decision values and mutation versions remain untouched.
// The drawer heading is the card title, so it keeps the person's own "#NNN" like the board does.
export const drawerCopy = (html, id = '') => html.replace(/(^|>)([^<]+)(?=<|$)/g, (_all, prefix, text, at) => {
  if (/^\s*$/.test(text)) return prefix + text;
  const clean = html.slice(0, at + prefix.length).endsWith('data-details-title>') ? cardTitle : boardCopy;
  return prefix + clean(id ? text.replaceAll(e(id), 'this card') : text).replace(/Needs me|Needs a decision/g, 'Needs you');
});

// Keep the phone state pills aligned with swipes and board refreshes.
export function bindDeckBoard(root) {
  const noop = () => {};
  if (typeof root?.querySelector !== 'function' || typeof root?.querySelectorAll !== 'function') return noop;
  const scroller = root.querySelector('.deck-board .board');
  if (!scroller || ['querySelector', 'querySelectorAll', 'getBoundingClientRect', 'addEventListener', 'removeEventListener'].some(method => typeof scroller[method] !== 'function')) return noop;
  const syncColumn = () => {
    if (!scroller || scroller.scrollWidth <= scroller.clientWidth) return;
    const columns = [...scroller.querySelectorAll('.col')], left = scroller.getBoundingClientRect().left;
    const closest = columns.reduce((best, col) => Math.abs(col.getBoundingClientRect().left - left) < Math.abs(best.getBoundingClientRect().left - left) ? col : best, columns[0]);
    if (!closest) return;
    columns.forEach(col => { col.dataset.active = String(col === closest); });
    root.querySelectorAll('[data-board-column]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.boardColumn === closest.dataset.status)));
  };
  scroller.addEventListener('scrollend', syncColumn);
  // Add card sits in the desktop title bar; app.js handles its click from the shell, so it needs no listener of its own.
  const add = root.querySelector('.deck-board .board-tools > .deck-board-add');
  if (add) seatActions(add);
  const activeColumn = scroller.querySelector('[data-active="true"]'), firstColumn = scroller.querySelector('.col');
  if (activeColumn && firstColumn && scroller.scrollWidth > scroller.clientWidth) scroller.scrollLeft = activeColumn.offsetLeft - firstColumn.offsetLeft;
  const stopMotion = startFields(root);
  return () => { scroller.removeEventListener('scrollend', syncColumn); stopMotion(); if (add) releaseActions(add); };
}
