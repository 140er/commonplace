## live

- **Paths:** `commonplace/live/`, `tests/test_live.py`, `tests/test_live_bridge.py`, `tests/test_live_chats.py`, `tests/deck_live.mjs`, `tests/test_deck_live_js.py`, `commonplace/web/static/deck-live.js`, `commonplace/web/static/deck-live.css`, `docs/live.md`
- **Owns:**

  - With the rewrite's new app (16 Dec 2026), the chat list in `web/ui/` is how a person sees and messages live threads; `docs/live.md` describes that app (chat list, orchestrators, archive, search, pin, history on opening, read-only sessions with Verder in T3).

  - The chat list for the rewrite (16 Dec 2026): `GET /api/live/chats` (views all, orchestrators, archived; search over title, project, host, model and last line; pages of 50; the threads asking for the owner, pinned or running on top), `POST /api/live/pin`, `POST /api/live/cancel`, phone notifications for `NEEDS-JEFFREY:` and `DONE:` (`notify.py`, through the owner's phone subscription, no thread words), and the `fetch` outbox kind that asks a bridge for an old thread's history.

  - The live mirror of agent threads (card: Jeffrey's ask of 14 Dec 2026): the workspace file `live.sqlite3` (`live_hosts`, `live_threads`, `live_items`, `live_outbox`, one `live_counter` rev) in `store.py`, the in-process wake-ups for readers (`hub.py`), `/api/live*` (`routes.py`) and the MCP tools `live_status`, `live_read` (`threads:read`) and `live_send` (`agents:send`, trusted only) in `tools.py`.

  - The host bridge (`bridge.py`, standard library only, `commonplace live bridge`): it reads the local T3 server (`/api/orchestration/shell`, `/threads/<id>/bounded`) with a T3 session it issues itself, follows standalone Claude Code transcripts, publishes changes and delivers queued messages with `t3 thread send`; `service.py` / `commonplace live install` set it up as a launchd agent or systemd user unit.

  - One-click host pairing (`pairing.py`): `POST /api/live/hosts` (signed-in owner) returns a one-time `curl … | sh` command; `GET /api/live/install?code=` (public, the code is the credential, 10 minutes, once) mints the host's bridge connection and answers the install script; `GET /api/live/bridge.py` serves the bridge program. Table `live_pairings` in the control database stores code hashes only.

  - The `#/live` page (`deck-live.js`, `deck-live.css`): hosts and threads with live status, a thread's timeline and the composer, fed by one SSE stream.

- **Promises:**

  - Every thread of a host is listed (bridge version 2 sends every thread row; only messages are limited to threads touched in three days, running, or asked for). A thread is an orchestrator when it started a subagent (T3 lineage) or its title says lead or orchestrator; pinned in T3 or in Commonplace keeps it on top. Sending into a thread silent for 7 days needs `confirm_stale` (409 `stale` otherwise), from the browser and from `live_send`. The history of an idle or failed T3 thread the host still lists leaves the mirror 14 days after it was last opened (its row and last line stay, and opening it fetches the history again); settled, archived and vanished threads and Claude Code sessions keep theirs, since the mirror may hold the only copy. A thread with no readable time is not treated as silent. A bridge older than version 2 never receives a `fetch` row.

  - Every change takes the next rev from one counter, so a reader holding `after=<rev>` misses nothing; an unchanged republish changes no rev.

  - Only the workspace owner reads the mirror: a signed-in owner, or an owner's token with `threads:read` (untrusted tokens never hold it). Only a signed-in owner or a trusted owner's token with `agents:send` queues a message. Only a token with `agents:publish` publishes or claims messages, and a host stays bound to the first bridge connection that published it.

  - Item text is redacted before storage and capped; the mirror keeps the newest 2,000 items per thread (the host keeps the full record). Events (`agent.signal`) carry the signal name, title and host only.

  - The bridge keeps rows the hub has not accepted in a bounded backlog and retries them, so a failed publish is not lost; batches stay under the hub's request cap; a message is sent into a thread at most once per bridge run, even when its acknowledgement is lost. The bridge sends its T3 session token only to a loopback T3 server.

  - A thread whose host stopped publishing reads as `unknown` (`host offline`), never as still running; a T3 thread that vanishes from the host is published once more as `settled`.

- **How it fails:**

  - A first sync of a big host queues more rows than the backlog bound: the bridge trims after publishing and drops items before thread rows. A T3 thread list that takes seconds to read is read at most every two read-times (last list stands in). A phone notification that fails is logged, not retried.

  - A host that has not published for 90 s shows offline; a message no bridge picked up in 10 minutes fails with a reason; a message claimed but not acknowledged is offered again after 3 minutes.

  - A source that is down (T3 server stopped, unreadable transcript) is logged and skipped; the other source keeps publishing. The bridge backs off up to 30 s while the hub is unreachable.

- **Tests:**

  - `tests/test_live_chats.py`: list, views, search and paging; orchestrators by child, title and pin; the 7-day confirmation; cancel; history fetched on opening and never sent to an old bridge; expiry; the full thread index with chunked publishing; backlog trim; slow thread-list back-off; the phone notification.

  - `tests/test_live.py`: publish and owner reads, owner-only and bridge-only access, redaction, signals and their events, the chat outbox round trip and long-poll wake, send refusals, the SSE stream pushing status and items, the MCP tools for Chief, the item cap, host binding, and `set_connection_live_scopes`.

  - `tests/test_live_bridge.py`: T3 item and status mapping, Claude Code transcripts (T3 sessions skipped), publish-once and chat delivery against a real hub, and retry after a failed publish. `tests/deck_live.mjs` covers the page's pure helpers.
