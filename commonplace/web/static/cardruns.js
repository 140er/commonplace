import { api as request, escape as e, elapsed } from "./api.js";
import { cardHTML, stripHTML, startFields, duration, clock, VISIBLE_STRIPS } from "./deck-cards.js";

// "Runs" in the card panel: the start jobs of one card, from GET /api/card-starts?task=<n>.
// The route answers only a signed-in owner (all jobs) or a trusted agent token (its own jobs); anyone
// else gets 403 or 404, and then the section stays hidden. So whoever sees a row here is the owner or
// the requester, and the owner-only "It started / It failed" choice is the server's call to refuse.
// The same section offers "Start agent". What it may offer comes from GET /api/card-starts/options
// (owner only): the board's own config, or the machines, projects and topics the owner can use.

const THREAD_ID = /^[A-Za-z0-9][A-Za-z0-9._:@-]{0,255}$/;

export const STATE_WORDS = {
  queued: "Waiting for the machine to pick it up",
  leased: "The machine has picked it up",
  starting: "Starting on the machine",
  started: "Started",
  failed: "Did not start",
  uncertain: "Not clear whether it started",
  cancelled: "Cancelled",
};

export const OUTCOME_WORDS = {
  project_not_configured: "The machine has no project set up for this card",
  topic_not_allowed: "The machine is not allowed to work on this topic",
  mode_not_allowed: "The machine does not allow this permission mode",
  config_invalid: "The machine's runner setup is not valid",
  binding_not_acked: "The machine has not confirmed its current setup",
  job_invalid: "The machine could not read the request",
  t3_missing: "The machine could not find its coding tool",
  busy: "The machine had reached its hourly limit",
  machine_revoked: "The machine was switched off or removed",
  binding_not_attested: "The machine is no longer attested by an owner",
  binding_epoch_changed: "The machine's setup changed after the request",
  restart_unknown: "The runner restarted while starting",
  spawn_ambiguous: "The runner lost track while starting",
};

export const outcomeWords = (code) => code ? OUTCOME_WORDS[code] || `Reason code: ${code}` : "";

const REFUSALS = {
  403: "Only a workspace owner or whoever requested this start can do that.",
  404: "This start no longer exists.",
};
export const refusalWords = (error) => {
  const text = String(error?.payload?.error || error?.message || "").replace(/^no: /, "");
  return text ? `${text[0].toUpperCase()}${text.slice(1)}${/[.!?]$/.test(text) ? "" : "."}` : REFUSALS[error?.status] || "That did not work. Try again.";
};

// Why a start cannot happen, in plain words with the next action. The key is the server's stable
// code (a refused start carries it as `code`; the options route returns it as `refusal`).
const START_REFUSALS = {
  no_machine: "No runner machine is set up, so a bot cannot run this card yet. Set one up in Admin; machines on the Cloud workspaces map are only checked.",
  machine_unavailable: "The machine this project starts agents on is switched off, removed or not attested. Check it in Admin > Runner machines.",
  binding_not_attested: "The machine is not attested yet. Attest it in Admin > Runner machines. The form asks for the provider instance id: it is filled in when the machine has reported it, otherwise read it on the machine (the one name under providerInstances in the T3 settings stored on that machine).",
  setup_waiting: "The machine you added connected and waits for your approval. Bots do not run on it in this version.",
  setup_unfinished: "The machine you added is not finished. Bots do not run on it in this version.",
  setup_only: "The machine you added only checks itself in this version. Bots do not run on it in this version.",
  origin_not_released: "This card came from outside the workspace and has not been released for agents. Release it first, then start an agent.",
  not_writable: "The machine's worker may not write on this project's wing. Give the machine that wing in Admin > Runner machines (Edit wings).",
  outside_worker_wing: "The machine's worker may not work on this project's wing. Give the machine that wing in Admin > Runner machines (Edit wings).",
  task_type_not_allowed: "The machine's worker may not take this type of card.",
  worker_unavailable: "The machine's worker connection is not available. Check the machine in Admin > Runner machines.",
  project_not_allowed: "The machine is not set up for the project this project's config names. Change the config or the machine's projects.",
  topic_not_allowed: "The machine is not allowed to work on the topic this project's config names. Change the config or the machine's topics.",
  mode_not_allowed: "The machine does not allow the permission mode this project's config names.",
  active_start: "An agent is already being started on this card. Wait for it, or cancel it in the list above.",
  started_recently: "An agent was started on this card less than a day ago. Look at its run above, or try again later.",
  busy: "The machine has reached its hourly limit of starts. Try again later.",
  at_cap: "This project already has as many agents working as it may. Start another when one finishes, or raise the limit in Project settings.",
  plan_pending: "This card carries the plan label. Approve the plan first, then start an agent.",
  model_unresolved: "No model is set for the agent's role. Choose one in Project settings.",
  config_changed: "The project's bot setup changed just now. Try again.",
  config_mismatch: "This project starts agents from its bot setup, so the machine, project and topic cannot be changed here.",
  use_orch_card_start: "This project starts agents from its bot setup. Only a signed-in workspace owner can start one from the card.",
  not_configured: "This project has no bot setup. Choose a machine, project and topic.",
};
// The Deck look says the problem once and lets the link say where to go (the Classic look keeps its longer sentences).
const DECK_REFUSALS = {
  no_machine: "No runner machine is set up, so a bot cannot run this card yet.",
  machine_unavailable: "The machine this project starts agents on is switched off, removed or not attested.",
  worker_unavailable: "The machine's worker connection is not available.",
};
// Where the person goes for the one working next step of a refusal.
const ADD_LINK = ["#/compute", "Open Add a machine"], ADMIN_LINK = ["#/admin", "Open Admin > Runner machines"];
const START_LINKS = { no_machine: ADMIN_LINK, setup_waiting: ADD_LINK, setup_unfinished: ADD_LINK, setup_only: ADD_LINK, machine_unavailable: ADMIN_LINK, binding_not_attested: ADMIN_LINK, not_writable: ADMIN_LINK, outside_worker_wing: ADMIN_LINK, worker_unavailable: ADMIN_LINK };
// The card cannot be started whatever the setup: show no Start control and no complaint.
export const NOT_CLAIMABLE = ["not_todo", "assigned", "proposal_open", "waiting_on_person", "blocked_by"];
const TEXT_CODES = { "card already has an active start": "active_start", "card was started recently": "started_recently" };

export const startRefusalWords = (error) => {
  const text = String(error?.payload?.error || error?.message || "").replace(/^no: /, "");
  const code = error?.payload?.code || TEXT_CODES[text] || text.match(/^(?:card is not startable: )?([a-z_]+)$/)?.[1];
  return START_REFUSALS[code] || refusalWords(error);
};

const ACTIVE = ["queued", "leased", "starting", "uncertain"];
const choices = (list, picked) => list.map((item) => `<option value="${e(item)}"${item === picked ? " selected" : ""}>${e(item)}</option>`).join("");

// The Start control for what the options route answered; empty when nothing should show.
function startHTML(start, jobs) {
  if (!start || NOT_CLAIMABLE.includes(start.refusal)) return "";
  const why = (text, link) => {
    const href = link?.[0] === '#/compute' && globalThis.document?.documentElement?.dataset?.ui === 'deck' ? '#/compute/management' : link?.[0];
    return `<p class="run-start-why" data-run-start-why>${e(text)}${link ? ` <a href="${e(href)}" data-run-start-link>${e(link[1])}</a>` : ""}</p>`;
  };
  const deck = globalThis.document?.documentElement?.dataset?.ui === "deck";
  if (start.refusal) return why((deck && DECK_REFUSALS[start.refusal]) || START_REFUSALS[start.refusal] || "An agent cannot be started on this card right now.", START_LINKS[start.refusal]);
  if (jobs.some((job) => job.state === "uncertain")) return why("Say above whether it started.");
  if (jobs.some((job) => ACTIVE.includes(job.state))) return why(START_REFUSALS.active_start);
  const button = `<button class="btn sm" type="submit">Start agent</button>`;
  if (start.configured) {
    return `<form class="run-start" data-run-start><p>Start an agent on <strong>${e(start.machine?.label || "the project's machine")}</strong> · project ${e(start.project)} · topic ${e(start.topic)}.</p>${button}</form>`;
  }
  const [first] = start.machines || [];
  if (!first) return "";
  const field = (name, label, list) => `<label class="run-start-field">${label}<select name="${name}">${choices(list)}</select></label>`;
  return `<form class="run-start" data-run-start><p>This project has no bot setup. Choose where the agent runs.</p><div class="run-start-row"><label class="run-start-field">Machine<select name="machine">${start.machines.map((m) => `<option value="${e(m.id)}">${e(m.label)}</option>`).join("")}</select></label>${field("project", "Project", first.projects)}${field("topic", "Topic", first.topics)}</div>${button}</form>`;
}

const ago = (at) => {
  const value = elapsed(at);
  return value === "now" ? "just now" : value === "—" ? "" : `${value} ago`;
};

// The ledger part of one run in the card panel's Runs list: how the run ended, its tokens, its cost
// and where its log is. `job.run` comes with each row of GET /api/card-starts. Every number is what the
// machine reported; a value nobody reported is shown as "not reported", never as zero or a guess.

export const RUN_WORDS = {
  completed: "Finished",
  errored: "Ended with an error",
  stopped: "Stopped",
};

// The words for a run that reported its end; "" while it has not (the start state is shown instead).
export const runStateWords = (job) => (job?.state === "started" && RUN_WORDS[job.run?.status]) || "";

const known = (value) => Number.isSafeInteger(value) && value >= 0;
const count = (value) => value.toLocaleString("en-US");

export function tokenWords(run) {
  const input = known(run?.input_tokens), output = known(run?.output_tokens);
  if (!input && !output) return "Tokens not reported";
  return `Tokens: ${input ? `${count(run.input_tokens)} in` : "in not reported"} · ${output ? `${count(run.output_tokens)} out` : "out not reported"}`;
}

// Cost is stored in millionths of the currency unit, so no float ever rounds it. `costAmount` is the number and unit alone ("" when
// nobody reported it); the Deck strip shows it on its header line.
export function costAmount(run) {
  if (!known(run?.cost_micros) || !/^[A-Z]{3}$/.test(run.currency || "")) return "";
  const whole = Math.floor(run.cost_micros / 1e6);
  const fraction = String(run.cost_micros % 1e6).padStart(6, "0").replace(/0{1,4}$/, "");
  return `${count(whole)}.${fraction} ${run.currency}`;
}
export const costWords = (run) => (costAmount(run) ? `Cost: ${costAmount(run)}` : "Cost not reported");

function logHTML(ref) {
  if (typeof ref !== "string" || !ref) return "";
  const link = /^https?:\/\/[^\s]+$/i.test(ref);
  return `<p class="run-log">Log: ${link ? `<a href="${e(ref)}" target="_blank" rel="noopener noreferrer">${e(ref)}</a>` : `<code>${e(ref)}</code>`}</p>`;
}

// `quiet` (the Deck look) leaves out the usage line while neither tokens nor cost were reported: "not reported" twice is noise.
export function runLedgerHTML(job, quiet = false) {
  const run = job?.run;
  if (!run || job.state !== "started") return "";
  const since = run.ended_at ? elapsed(run.ended_at) : "";
  // The Deck look says the age in the strip's header, so its "Ended ... ago" line is left out.
  const ended = run.ended_at && !quiet ? `<p class="run-ended">Ended <time datetime="${e(run.ended_at)}" title="${e(run.ended_at)}">${e(since === "now" ? "just now" : since === "—" ? run.ended_at : `${since} ago`)}</time></p>` : "";
  const silent = quiet && !known(run.input_tokens) && !known(run.output_tokens) && !known(run.cost_micros);
  return `${ended}${silent ? "" : `<p class="run-usage">${e(tokenWords(run))} · ${e(costWords(run))}</p>`}${logHTML(run.log_ref)}`;
}

// What of a run the person reads in both looks: where it ran, why it stopped, the thread, the ledger and the controls.
function runParts(job) {
  const reason = outcomeWords(job.outcome_code);
  const machine = job.machine_label ? ` · ${e(job.machine_label)}` : "";
  const when = job.updated_at ? ` · <time datetime="${e(job.updated_at)}" title="${e(job.updated_at)}">${e(ago(job.updated_at))}</time>` : "";
  const cancel = ["queued", "leased", "starting"].includes(job.state) ? `<button class="btn sm" type="button" data-run-cancel="${e(job.job)}">Cancel</button>` : "";
  const resolve = job.state === "uncertain"
    ? `<form class="run-resolve" data-run-resolve="${e(job.job)}"><p>If it did start, paste the thread id of the agent that is running it.</p><div class="run-resolve-row"><label class="sr" for="run-thread-${e(job.job)}">Thread id</label><input id="run-thread-${e(job.job)}" name="thread" autocomplete="off" spellcheck="false" maxlength="256" placeholder="Thread id"><button class="btn sm" type="submit" value="started">It started</button><button class="btn sm" type="submit" value="failed" formnovalidate>It failed</button></div></form>`
    : "";
  return { machine, when, cancel, resolve, reason: reason ? `<p class="run-reason">${e(reason)}</p>` : "", thread: job.thread_id ? `<p class="run-thread">Thread <code>${e(job.thread_id)}</code></p>` : "" };
}

function runHTML(job) {
  const { machine, when, cancel, resolve, reason, thread } = runParts(job);
  return `<li data-run="${e(job.job)}" data-state="${e(job.state)}"><p class="run-line"><span class="tag run-state">${e(runStateWords(job) || STATE_WORDS[job.state] || job.state)}</span>${machine}${when}</p>${reason}${thread}${runLedgerHTML(job)}${cancel}${resolve}</li>`;
}

// One quiet line: where it ran and the thread it started. The age is said once, in the header or the "Ended" line.
const metaLine = ({ machine }, job, withThread = true, withMachine = true) => {
  const place = withMachine ? machine.replace(/^ · /, "") : "";
  const thread = withThread && job.thread_id ? `Thread <code class="run-thread-id" title="Agent thread">${e(job.thread_id)}</code>` : "";
  const text = [place, thread].filter(Boolean).join(' <span class="run-sep" aria-hidden="true">·</span> ');
  return text ? `<p class="run-line">${text}</p>` : "";
};

// ── The Deck look: the running run is a card with a progress field, finished runs are strips behind it ──
// What animates is what is in flight. The machine's own rows say so for a start that is queued, picked up, starting or unclear.
// A started run stays "started" after it ends (only the run ledger learns of the end), so what keeps it in flight is the card:
// the newest started run with no reported end is live only while its card is still being worked on (doing, held by a worker).
// Any other start without an end is shown still, as "no end reported".
export const isWorking = (card) => card?.status === "doing" && card?.need === "working";
export function liveJobs(jobs, working = false) {
  const open = jobs.filter((job) => job.state === "started" && !job.run?.ended_at && !!job.run);
  const newest = working ? open.at(-1) : null;
  return jobs.filter((job) => ACTIVE.includes(job.state) || job === newest);
}
const unreported = (job) => job.state === "started" && !job.run?.ended_at;
// The mark of a finished run: it ran to its end, it ended in an error, or it never ran or has no reported end.
function endOf(job) {
  if (job.state === "started") return unreported(job) ? "skipped" : job.run.status === "errored" ? "fail" : job.run.status === "stopped" ? "skipped" : "pass";
  return job.state === "failed" ? "fail" : "skipped";
}
const seconds = (from, to) => { const span = (Date.parse(to) - Date.parse(from)) / 1000; return Number.isFinite(span) && span >= 0 ? span : null; };
const since = (job) => seconds(job.run?.started_at || job.updated_at, new Date().toISOString());
const titleOf = (job) => runStateWords(job) || STATE_WORDS[job.state] || job.state;

// The card's start refusal says the run's machine cannot be reached (no machine, not attested, switched off, or its worker is gone):
// whatever the machine "has" cannot be followed.
export const UNREACHABLE = ["worker_unavailable", "machine_unavailable", "no_machine", "binding_not_attested"];
export const isUnreachable = (start) => UNREACHABLE.includes(start?.refusal);
// The phase colour of a run that is going: the card's own (blue while Building, pink while Checking). Every live state wears it, and
// the marks tell the states apart; gold, violet and pink mean other things elsewhere (Needs you, In review, Checking).
export const livePhase = (card) => (card?.need === "checks" ? "pink" : "blue");

// What each live state says: the title, the words before and after its counting time, and the mark it wears.
const LIVE = {
  queued: { title: "Queued", before: "queued", after: "ago", state: "queued" },
  leased: { title: "Picked up", before: "picked up", after: "ago", state: "leased" },
  starting: { title: "Starting", before: "starting for", after: "", state: "starting" },
  started: { title: "Running", before: "so far", after: "", state: "running" },
  uncertain: { title: "Not clear", before: "not clear for", after: "", state: "unclear" },
};

function liveRunHTML(job, { unreachable = false, phase = "blue" } = {}) {
  const parts = runParts(job), { cancel, resolve, reason } = parts;
  const words = STATE_WORDS[job.state] || job.state, sofar = since(job), kind = LIVE[job.state] || LIVE.queued;
  // On a machine that cannot be reached a queued run stays "Queued" (it waits until the machine can be reached); a run the machine
  // had picked up or started becomes "Not clear": a still card, no sweeping field. Every time keeps counting, with its words.
  const queuedOnLost = unreachable && job.state === "queued";
  const lost = job.state === "uncertain" || (unreachable && !queuedOnLost);
  const running = job.state === "started" && !lost;
  // A started run says where it started in its log line, so its meta line carries only the thread.
  const body = `${metaLine(parts, job, true, !running)}${reason}${runLedgerHTML(job, true)}${cancel}${resolve}`;
  const uncertain = job.state === "uncertain";
  const before = lost ? (uncertain ? "not clear for" : job.state === "started" || job.state === "starting" ? "started" : kind.before) : kind.before;
  const after = lost ? (uncertain ? "" : "ago") : kind.after;
  const log = running ? (job.machine_label ? `Started on ${job.machine_label}` : "Started") : queuedOnLost ? "Waits until the machine can be reached" : lost && job.state !== "uncertain" ? "The machine cannot be reached, so this run cannot be followed" : words;
  const card = cardHTML({
    state: lost ? "unclear" : running ? "running" : kind.state, phase: lost ? "" : phase, title: lost ? "Not clear" : kind.title,
    time: sofar == null ? "" : duration(sofar), live: sofar, liveLabel: before, liveSuffix: after,
    stamp: clock(job.run?.started_at || job.updated_at), log, field: running, progress: running ? null : 0, body,
    label: `${lost ? "Not clear" : kind.title}: ${words}`,
  });
  return `<li data-run="${e(job.job)}" data-state="${e(job.state)}">${card}</li>`;
}

// What a finished run says about itself: how long it ran ("ran 14m 00s"), or else how long ago it was ("21h ago"), once.
const spanOf = (job) => seconds(job.run?.started_at, job.run?.ended_at);
const headTime = (job) => (spanOf(job) == null ? ago(job.updated_at) : ago(job.run.ended_at) || ago(job.updated_at));
const ranWords = (job) => (spanOf(job) == null ? "" : `ran ${duration(spanOf(job))}`);
// The one-line reason of a run that did not go well, shown on its strip so it reads at a glance. An error that reported no reason
// gives "", and the strip says so quietly instead of printing a generic red sentence.
const noteOf = (job) => unreported(job) ? "Started, and nothing more was reported" : outcomeWords(job.outcome_code);
const finishedTitle = (job) => unreported(job) ? "No end reported" : titleOf(job);

function finishedRunHTML(job, depth, opened = new Set()) {
  // The strip's lines under its header: why it went badly (red only for a real reason; a quiet "No reason reported" with the log link
  // otherwise), then the thread it ran in, as code. Tokens stay behind the chevron. On a phone "ran ..." and the cost take a line of their own.
  const parts = runParts(job), failed = endOf(job) === "fail", why = endOf(job) === "pass" ? "" : noteOf(job);
  const logRef = job.state === "started" && typeof job.run?.log_ref === "string" && /^https?:\/\/[^\s]+$/i.test(job.run.log_ref) ? job.run.log_ref : "";
  const quiet = failed && !why ? `No reason reported${logRef ? ` · <a href="${e(logRef)}" target="_blank" rel="noopener noreferrer">Log</a>` : ""}` : "";
  const thread = job.thread_id ? `Thread <code class="run-thread-id" title="Agent thread">${e(job.thread_id)}</code>` : "";
  const cost = job.state === "started" ? costAmount(job.run) : "", ran = ranWords(job);
  const body = `${metaLine(parts, job, false)}${why ? "" : parts.reason}${runLedgerHTML(job, true)}`;
  const strip = stripHTML({
    state: endOf(job), phase: "", title: finishedTitle(job), time: unreported(job) ? ago(job.run?.started_at || job.updated_at) : headTime(job),
    note: why, noteHTML: quiet, quiet: !!quiet, threadHTML: thread, figures: [ran, cost ? `cost ${cost}` : ""].filter(Boolean).join(" · "), body, open: opened.has(job.job),
  });
  return `<li data-run="${e(job.job)}" data-state="${e(job.state)}" data-depth="${depth}">${strip}</li>`;
}

// With no run going, a failure or a start with no reported end is the card in front (still, no field), so the section opens on it.
function lastRunHTML(job) {
  const parts = runParts(job), end = endOf(job), lost = unreported(job);
  const log = lost ? noteOf(job) : outcomeWords(job.outcome_code) || titleOf(job);
  const body = `${metaLine(parts, job)}${runLedgerHTML(job, true)}`;
  const card = cardHTML({ state: end, phase: "", title: finishedTitle(job), time: lost ? ago(job.run?.started_at || job.updated_at) : headTime(job), stamp: clock(job.run?.ended_at || job.run?.started_at || job.updated_at), log, field: false, body, label: finishedTitle(job) });
  return `<li data-run="${e(job.job)}" data-state="${e(job.state)}">${card}</li>`;
}

// The list for a card's runs: the live runs first (on a phone the drawer shows the top of the section above its action bar),
// then a failure or lost start as the card, then the finished runs as strips, newest nearest, three stacked and the rest folded.
function runDeckHTML(jobs, working, opened, { start = null, phase = "blue" } = {}) {
  const live = liveJobs(jobs, working), done = jobs.filter((job) => !live.includes(job));
  const last = done.at(-1), front = !live.length && last && endOf(last) !== "pass" ? last : null, behind = (front ? done.slice(0, -1) : done).reverse();
  const shown = behind.slice(0, VISIBLE_STRIPS), older = behind.slice(VISIBLE_STRIPS);
  const strips = shown.map((job, index) => finishedRunHTML(job, index + 1, opened)).join("");
  const fold = older.length ? `<details class="dk-fold"${opened.has(FOLD) ? " open" : ""}><summary>${older.length} earlier ${older.length === 1 ? "run" : "runs"}</summary><ul class="run-list dk-runs">${older.map((job) => finishedRunHTML(job, 3, opened)).join("")}</ul></details>` : "";
  return `<ul class="run-list dk-runs">${live.map((job) => liveRunHTML(job, { unreachable: isUnreachable(start), phase })).join("")}${front ? lastRunHTML(front) : ""}${strips}</ul>${fold}`;
}

const deckLook = () => globalThis.document?.documentElement?.dataset?.ui === "deck";

// The inner HTML of the section for a loaded list; `note` is the last refusal or confirmation.
// `opened` holds the strips (job ids) and the fold the person has open, so a redraw keeps them open.
export function cardRunsHTML(jobs, note = "", start = null, deck = deckLook(), working = false, opened = new Set(), phase = "blue") {
  const list = !jobs.length ? `<p class="run-empty">No bot run has started on this card.</p>` : deck ? runDeckHTML(jobs, working, opened, { start, phase }) : `<ul class="run-list">${jobs.map(runHTML).join("")}</ul>`;
  return `<div class="sec-h"><h3>Runs</h3></div>${list}${startHTML(start, jobs)}<p class="run-note" role="status" aria-live="polite">${e(note)}</p>`;
}

const slotHTML = (inner = "") => `<section class="card-runs" data-card-runs aria-label="Runs"${inner ? "" : " hidden"}>${inner}</section>`;
// A redraw of the panel shows the last list (and Start control) at once; attachCardRuns then refreshes it.
const cache = new Map();
const keyOf = (card) => `${card.board}/${card.number}`;
const FOLD = "fold";
const openStrips = new Map();
const openOf = (card) => openStrips.get(keyOf(card)) || new Set();

// The one insertion renderDetails makes: an empty, hidden section, or the last known list.
export const cardRunsSlot = (card) => slotHTML(cache.has(keyOf(card)) ? cardRunsHTML(cache.get(keyOf(card)).jobs, "", cache.get(keyOf(card)).start, undefined, isWorking(card), openOf(card), livePhase(card)) : "");

// Load the card's runs into the slot inside `mount` and wire Cancel and the owner's choice.
export async function attachCardRuns(mount, card, { api = request } = {}) {
  const slot = mount.querySelector?.("[data-card-runs]");
  if (!slot || card?.number == null) return;
  const key = keyOf(card);
  let revision = 0;
  const live = (token) => token === revision && slot.isConnected;
  let current = { jobs: [], start: null }, stopMotion = () => {};
  const show = (jobs, note = "", start = current.start) => {
    // A refresh must not undo what the owner picked in the Start form.
    const picked = Object.fromEntries(["machine", "project", "topic"].map((name) => [name, slot.querySelector?.(`[data-run-start] [name="${name}"]`)?.value]));
    current = { jobs, start };
    cache.set(key, current);
    stopMotion();
    slot.innerHTML = cardRunsHTML(jobs, note, start, undefined, isWorking(card), openOf(card), livePhase(card));
    slot.hidden = false;
    stopMotion = startFields(slot);
    for (const [name, value] of Object.entries(picked)) {
      const select = value ? slot.querySelector?.(`[data-run-start] [name="${name}"]`) : null;
      if (select && [...(select.options || [])].some((option) => option.value === value)) select.value = value;
    }
  };
  async function load(note = "") {
    const token = ++revision;
    try {
      const task = encodeURIComponent(card.number);
      // Only the owner may read the options; for anyone else the Start control stays away.
      const [jobs, start] = await Promise.all([api(`/api/card-starts?task=${task}`), api(`/api/card-starts/options?task=${task}`).catch(() => null)]);
      const usable = start && typeof start === "object" && !Array.isArray(start) ? start : null;
      if (live(token)) show(Array.isArray(jobs) ? jobs : [], note, usable);
    } catch (error) {
      if (!live(token)) return;
      // Not allowed to see start jobs (a member) or no such card: show nothing rather than an error.
      if ([403, 404].includes(error?.status)) { cache.delete(key); slot.hidden = true; slot.innerHTML = ""; }
      else if (cache.has(key)) show(cache.get(key).jobs, "Could not refresh the runs. Showing the last list.");
    }
  }
  async function act(button, path, body, { done, words = refusalWords } = {}) {
    const row = button.closest?.("[data-run]");
    row?.querySelectorAll("button, input").forEach((control) => { control.disabled = true; });
    let note;
    try {
      const result = await api(path, { method: "POST", body });
      note = done || (result?.state === "cancelled" ? "Cancelled." : result?.state === "starting" ? "Cancel requested. The machine had already begun, so it may still start." : "Saved.");
    } catch (error) {
      note = words(error);
    }
    // A refusal usually means the job moved on: reload so the list shows what is true now.
    await load(note);
  }
  // Remember which strips (and the fold) are open: the list is drawn again on every refresh.
  slot.addEventListener("toggle", (event) => {
    const box = event.target;
    const id = box?.classList?.contains?.("dk-fold") ? FOLD : box?.classList?.contains?.("dk-strip") ? box.closest?.("[data-run]")?.dataset.run : null;
    if (!id) return;
    const set = openStrips.get(key) || new Set();
    if (box.open) set.add(id); else set.delete(id);
    openStrips.set(key, set);
  }, true);
  slot.addEventListener("click", (event) => {
    const button = event.target.closest("[data-run-cancel]");
    if (button) void act(button, `/api/card-starts/${encodeURIComponent(button.dataset.runCancel)}/cancel`, {});
  });
  // Another machine has other projects and topics: offer only what it allows.
  slot.addEventListener("change", (event) => {
    const select = event.target;
    const form = select?.closest?.("[data-run-start]");
    const machine = select?.name === "machine" && current.start?.machines?.find((item) => item.id === select.value);
    if (!form || !machine) return;
    form.elements.project.innerHTML = choices(machine.projects);
    form.elements.topic.innerHTML = choices(machine.topics);
  });
  slot.addEventListener("submit", (event) => {
    const start = event.target.closest("[data-run-start]");
    if (start) {
      event.preventDefault();
      const button = start.querySelector("button");
      if (button?.disabled) return;
      if (button) button.disabled = true;
      const body = { task: card.number };
      if (!current.start?.configured) for (const name of ["machine", "project", "topic"]) body[name] = start.elements[name].value;
      void act(button || start, "/api/card-starts", body, { done: "Asked the machine to start an agent. It appears in the list above.", words: startRefusalWords });
      return;
    }
    const form = event.target.closest("[data-run-resolve]");
    if (!form) return;
    event.preventDefault();
    const outcome = event.submitter?.value;
    if (!["started", "failed"].includes(outcome)) return;
    const thread = form.elements.thread.value.trim();
    const note = slot.querySelector(".run-note");
    if (outcome === "started" && !THREAD_ID.test(thread)) {
      if (note) note.textContent = "Paste the thread id so the card can link to it, or choose It failed.";
      form.elements.thread.focus();
      return;
    }
    void act(form.querySelector("button"), `/api/card-starts/${encodeURIComponent(form.dataset.runResolve)}/resolve`, outcome === "started" ? { outcome, thread_id: thread } : { outcome });
  });
  await load();
}
