### Commonplace rewrite: chats first (16 Dec 2026)

The owner said Commonplace was unusable because they could not see all their agent chats or talk to them. The rewrite plan and scope live in `docs/rewrite/` (Dutch); evidence per phase in `docs/rewrite/EVIDENCE.md`. Decisions:

- **New frontend, existing backend.** Every old page goes; the live mirror, auth, tokens, push, redaction, sync and memory stay. Backend of old features stays until a separate decision.
- **No model choice anywhere before seeing or talking to a chat.** A T3 thread answers with its own model; Commonplace only shows it as a label.
- **M** (phase 0): send → delivered 2.6 s, answer visible 12.5 s, against a real T3 thread through a local gateway and the shipped bridge. The Linux host has 4,539 threads of which the 3-day window published 302; the T3 `shell` read is 13.8 MB and 6.2 s.
- **Every thread listed, history on request** (phase 1): bridge version 2 publishes every thread row in chunks of 400 and messages only for recent, running or requested threads; opening an old chat queues an outbox `fetch`, never sent to an older bridge. A first sync queues more rows than the 20,000-row backlog, so the backlog is trimmed after publishing and drops items before thread rows (it dropped 730 thread rows before, M). A slow T3 thread list is read at most every two read-times. **M**: a real 46-day-old thread's 64 items came back in 2.4 s.
- **Sending safely** (phase 2): 7 days of silence needs `confirm_stale`, in the API and MCP; a queued message waits up to 24 h for an offline host and can be withdrawn. **M**: send → delivered 1.9 s, answer 11.7 s on the Linux host.
- **The app** (phase 3): `commonplace/web/ui/`, plain modules, no build; list, chat, settings. **M** (local gateway, phone viewport): list 0.14 s, old chat with fetched history 0.10 s.
- **Old pages out of sight** (phase 4, part 2): the gateway serves only `commonplace/web/ui/`; tests of old pages that the switch breaks go, and the inert old files follow in small removal pull requests (diff size limits).
