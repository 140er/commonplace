## live

- **Paths:** `commonplace/live/`, `tests/test_live.py`, `tests/test_live_bridge.py`, `tests/deck_live.mjs`, `tests/test_deck_live_js.py`, `commonplace/web/static/deck-live.js`, `commonplace/web/static/deck-live.css`, `docs/live.md`
- **Owns:**

  - The live mirror of agent threads (card: Jeffrey's ask of 14 Dec 2026): the workspace file `live.sqlite3` (`live_hosts`, `live_threads`, `live_items`, `live_outbox`, one `live_counter` rev) in `store.py`, the in-process wake-ups for readers (`hub.py`), `/api/live*` (`routes.py`) and the MCP tools `live_status`, `live_read` (`threads:read`) and `live_send` (`agents:send`, trusted only) in `tools.py`.

  - The host bridge (`bridge.py`, standard library only, `commonplace live bridge`): it reads the local T3 server (`/api/orchestration/shell`, `/threads/<id>/bounded`) with a T3 session it issues itself, follows standalone Claude Code transcripts, publishes changes and delivers queued messages with `t3 thread send`; `service.py` / `commonplace live install` set it up as a launchd agent or systemd user unit.

  - The `#/live` page (`deck-live.js`, `deck-live.css`): hosts and threads with live status, a thread's timeline and the composer, fed by one SSE stream.

- **Promises:**

  - Every change takes the next rev from one counter, so a reader holding `after=<rev>` misses nothing; an unchanged republish changes no rev.

  - Only the workspace owner reads the mirror: a signed-in owner, or an owner's token with `threads:read` (untrusted tokens never hold it). Only a signed-in owner or a trusted owner's token with `agents:send` queues a message. Only a token with `agents:publish` publishes or claims messages, and a host stays bound to the first bridge connection that published it.

  - Item text is redacted before storage and capped; the mirror keeps the newest 2,000 items per thread (the host keeps the full record). Events (`agent.signal`) carry the signal name, title and host only.

  - The bridge never sends a cursor forward before the hub accepted the batch, so a failed publish is retried, not lost.

- **How it fails:**

  - A host that has not published for 90 s shows offline; a message no bridge picked up in 10 minutes fails with a reason; a message claimed but not acknowledged is offered again after 3 minutes.

  - A source that is down (T3 server stopped, unreadable transcript) is logged and skipped; the other source keeps publishing. The bridge backs off up to 30 s while the hub is unreachable.

- **Tests:**

  - `tests/test_live.py`: publish and owner reads, owner-only and bridge-only access, redaction, signals and their events, the chat outbox round trip and long-poll wake, send refusals, the SSE stream pushing status and items, the MCP tools for Chief, the item cap, host binding, and `set_connection_live_scopes`.

  - `tests/test_live_bridge.py`: T3 item and status mapping, Claude Code transcripts (T3 sessions skipped), publish-once and chat delivery against a real hub, and retry after a failed publish. `tests/deck_live.mjs` covers the page's pure helpers.
