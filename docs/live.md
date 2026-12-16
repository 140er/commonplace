# Live agents

The chat list of the app (`#/`) shows every agent thread on your machines as it runs: status,
messages and tool calls stream in without a refresh, and you can type into any T3 thread.
Agents see the same through MCP, and they all share one memory.

```
T3 server / Claude Code transcripts ──► commonplace live bridge (per host, outbound only)
        ▲                                     │ POST /api/live/publish
        │ t3 thread send                       │ GET  /api/live/outbox (long-poll)
        └──────────────────────────────────────┤
                                               ▼
                                Commonplace ── SSE /api/live/stream ──► Live page
                                            ── MCP live_status / live_read / live_send ──► agents
```

## What is mirrored

| Source | Status | Messages and tool calls | Chat into it |
|---|---|---|---|
| T3 threads (Mac, t3code-home) | running, waiting, idle, error, settled | yes | yes |
| Claude Code sessions not run by T3 (desktop app, terminal) | running while the transcript is written | yes | no |

The mirror is a live view, not memory: item text is redacted for secrets and capped (8,000
characters from the bridge, 20,000 stored), and the newest 2,000 items per thread are kept. The
host keeps the full record, and verbatim transcripts reach memory through sync. Only the workspace owner, and the owner's tokens with
`threads:read`, can read it.

**Signals.** An assistant message that starts with `INFO:`, `NEEDS-JEFFREY:` or `DONE:` becomes
the thread's signal. It shows on the Live page, in `live_status`, and as an `agent.signal` event
(label only) for webhooks.

## Every chat, and talking to it

The app opens on the chat list (`/app/`): every thread of every host, newest first, with the
ones asking for you, pinned or running on top. **Orchestrators** lists threads that started a
subagent or whose title says lead or orchestrator; **Archief** holds archived threads. The search
field matches title, project, host, model and last line across all chats.

A bridge (version 2) lists every thread but sends messages only for threads touched in the last
three days or running. Opening an older chat asks its bridge for the history (a `fetch` row in
the outbox; it is never delivered as a message). For an idle or failed thread the host still lists,
that copy leaves the mirror 14 days after you last opened it (the host keeps the full record and sends
it again); a settled, archived or vanished thread keeps its history in the mirror.

A chat answers with its own model on its host; Commonplace never asks for one. Sending into a
thread silent for 7 days or more asks once for confirmation (`confirm_stale`). A message for an
offline host waits up to 24 hours and can be withdrawn while queued. A star pins a chat to the
top. Claude Code sessions outside T3 are read-only and offer **Verder in T3** (the host's
`COMMONPLACE_LIVE_T3_URL`, else the session id to copy).

With phone notifications on (Settings), a `NEEDS-JEFFREY:` or `DONE:` line sends a notification
that names no content and opens the chat.

## Set up a host

On the Live page, click **+**, type a host name (`mac`, `t3code-home`) and **Add**. Run the
command it shows on that machine:

```bash
command -v python3 >/dev/null && curl -fsSL 'https://app.cmmn.dev/api/live/install?code=…' | sh
```

The code works once, for 10 minutes. Redeeming it mints the host's bridge connection
(`agents:publish` only, trusted) and starts the bridge as a user service (launchd on macOS,
systemd on Linux); it finds the T3 CLI itself (`t3-mac` with `~/.t3-mac`, else `t3`). Adding a
host again replaces its bridge. Nothing else asks for approval on the machine. The code travels
in the URL, so proxy access logs may hold it; it is spent on first use and expires after 10
minutes. If the install stops halfway, add the host again (that also revokes the unused bridge).

The bridge reads with its own read-only T3 session (`orchestration:read`, sent only to the
local T3 server); delivering a message runs `t3 thread send`, which signs in as the machine's
owner for that one call, like any `t3` command. The session token is kept in `~/.commonplace/live/` (mode 0600). Logs:
`~/.commonplace/live/bridge.log`. Operators can do the same by hand:
`commonplace token add live-bridge:mac --workspace WS --client other --scopes agents:publish
--trust trusted | commonplace live install --hub https://app.cmmn.dev --host mac`.

| Host | `--host` | `--t3` | `--t3-home` |
|---|---|---|---|
| Jeffrey's Mac (T3 on :3774) | `mac` | `t3-mac` | `~/.t3-mac` |
| t3code-home | `t3code-home` | `t3` | `~/.t3` |

## Set up an agent

Every agent gets the Commonplace MCP server with its own connection token, so memory and live
status are the same everywhere. Use the MCP URL from **Settings → Agents** (`https://cmmn.dev/mcp`
for app.cmmn.dev); the bridge uses the app URL (`https://app.cmmn.dev`).

**Token** (one per agent and host, so each can be revoked alone):

```bash
commonplace token add claude-code:mac --workspace WS --client claude-code --profile standard \
  --scopes memory:read,memory:write,threads:read --read-wings '*' \
  --write-wings 'shared,project_*' --write-wing shared --trust trusted
```

Agents read every wing they are allowed (the owner-only `private` wing needs `private:read`,
which agent tokens do not get) and write durable facts to `shared`.

**Claude Code and T3's Claude threads**: `~/.claude.json` (mode 0600):

```json
{"mcpServers": {"commonplace": {"type": "http", "url": "https://cmmn.dev/mcp",
  "headers": {"Authorization": "Bearer cmmn_…"}}}}
```

**Codex and T3's Codex threads**: `~/.codex/config.toml`:

```toml
[mcp_servers.commonplace]
url = "https://cmmn.dev/mcp"
http_headers = { Authorization = "Bearer cmmn_…" }
```

**Instructions** (`~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`), so agents use it without being told:

```markdown
## Shared memory and live status (Commonplace)
- At the start of a task, `memory_search` the project and topic; trust the code over memory when they differ.
- Save durable facts (decisions, preferences, environment facts, lessons) with `memory_save`, in the exact words.
- Start milestone lines with `INFO:`, decisions you need from Jeffrey with `NEEDS-JEFFREY:`, the final report with `DONE:`.
- `live_status` shows what other agents are doing.
```

**Chief** (or any trusted agent that must message threads) also needs `agents:send`:

```bash
commonplace token live-scopes grokbot --workspace WS --add agents:send
```

## MCP tools

| Tool | Scope | Use |
|---|---|---|
| `live_status` | `threads:read` | hosts, active threads (`include_idle` for all), newest signals (`signals_after`) |
| `live_read` | `threads:read` | a thread's newest items; `after=<rev>` for only newer ones |
| `live_send` | `agents:send` (trusted) | queue a message; the bridge delivers it within seconds |
| `memory_search`, `memory_save` | `memory:read`, `memory:write` | the shared memory |

## HTTP

`GET /api/live`, `GET /api/live/chats?view=&q=&limit=&offset=`, `GET /api/live/thread?id=`,
`POST /api/live/pin`, `POST /api/live/cancel`, `GET /api/live/stream?after=&thread=` (SSE,
`changes` frames with the changed hosts, threads, items and outbox rows), `POST /api/live/send`;
bridges use `POST /api/live/publish`, `GET /api/live/outbox?host=&wait=` and
`POST /api/live/outbox/ack`.
