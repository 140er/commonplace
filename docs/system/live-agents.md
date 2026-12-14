### Live agents: one mirror, one rev, one SSE stream (14 Dec 2026)

Jeffrey asked for one place where he and Chief see every agent thread live, chat into it, and where every agent shares one memory. Decisions:

- **Pull at the edge, push to the browser.** Agent hosts sit behind NAT, so a bridge on each host makes outbound calls only: it publishes thread and item changes (`POST /api/live/publish`, about once a second while something changes, a heartbeat every 30 s) and long-polls its outbox (25 s). The hub wakes SSE readers and long-polls in-process (`live/hub.py`), so the gateway stays one process with no broker. **M**: local round trip app → agent reply rendered 2.6 s, Chief `live_send` → reply via `live_read` 3.3 s (mostly model time); bridge poll of 12 T3 threads 20 ms after the first 0.6 s load.
- **One rev counter per workspace** orders hosts, threads, items and outbox rows; `after=<rev>` is the only cursor (SSE `id:` and `Last-Event-ID`). A capped batch reports the highest rev every list fully covers.
- **Store:** `live.sqlite3` per workspace, new tables only, opened like the chat replies file (encrypted with the workspace). It is a mirror: the newest 2,000 items per thread, text redacted and capped at 20,000 characters. The source host keeps the full record; transcripts reach memory separately through sync.
- **Shared memory is the existing palace.** Every agent (Mac, t3code-home, Chief) connects to the same workspace with its own token and the same read wings; durable facts go to `shared` with `memory_save`. No second memory store.
- **Scopes:** reading uses `threads:read`; messaging an agent (`agents:send`) runs work on the owner's machines, so it is trusted-only; bridges hold `agents:publish` and nothing else useful.
- **Residuals:** standalone Claude Code sessions are read-only (no inbound channel); SSE holds one gateway thread per open stream for up to 10 minutes (capped per workspace); signal names follow the owner's convention (`NEEDS-JEFFREY`).
