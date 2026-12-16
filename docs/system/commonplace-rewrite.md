### Commonplace rewrite: chats first (16 Dec 2026)

The owner said Commonplace was unusable because he could not see all his agent chats or talk to them. The rewrite plan and scope live in `docs/rewrite/` (Dutch); evidence per phase in `docs/rewrite/EVIDENCE.md`. Decisions:

- **New frontend, existing backend.** Every old page goes; the live mirror, auth, tokens, push, redaction, sync and memory stay. Backend of old features stays until a separate decision.
- **No model choice anywhere before seeing or talking to a chat.** A T3 thread answers with its own model; Commonplace only shows it as a label.
- **M** (phase 0): send → delivered 2.6 s, answer visible 12.5 s, against a real T3 thread through a local gateway and the shipped bridge. t3code-home has 4,539 threads of which the 3-day window published 302; the T3 `shell` read is 13.8 MB and 6.2 s.
