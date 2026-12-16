"""HTTP for live agent threads.

Readers (the workspace owner's browser, or an owner's token with ``threads:read``):

    GET  /api/live                       hosts and threads, newest first, plus the current rev
    GET  /api/live/chats?view=&q=&limit=&offset=   the chat list: a page of threads plus
                                               the ones that need attention (``view``: all,
                                               orchestrators, archived)
    GET  /api/live/thread?id=&after=&limit=   one thread, its newest items and outbox; an old
                                               thread with no history in the mirror asks its
                                               bridge for it (``fetch``)
    GET  /api/live/stream?after=&thread=      Server-Sent Events: ``changes`` frames
    POST /api/live/send {thread, text, confirm_stale}   queue a message for the thread's agent
                                               (browser, or a token with ``agents:send``); a
                                               thread silent for 7 days answers 409 ``stale``
                                               unless ``confirm_stale`` is true
    POST /api/live/cancel {id}                 withdraw a message no bridge picked up yet
    POST /api/live/pin {thread, pinned}        pin a thread to the top of the chat list

Bridges (a token with ``agents:publish``):

    POST /api/live/publish {host, label, kinds, version, threads, items}
    GET  /api/live/outbox?host=&wait=     long-poll for queued messages (claims them)
    POST /api/live/outbox/ack {host, id, ok, detail}
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time

from commonplace import events
from commonplace.http_util import log_failure, query, read_json, require_principal, send_json
from commonplace.live import hub, notify
from commonplace.live.store import Invalid, Missing, Stale, open_live

logger = logging.getLogger("commonplace.live")

READ_SCOPE = "threads:read"
SEND_SCOPE = "agents:send"
PUBLISH_SCOPE = "agents:publish"
HOST_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
STREAM_PING_S = 15
STREAM_MAX_S = 600  # a stream ends after this; EventSource reconnects with its last rev
OUTBOX_MAX_WAIT_S = 25


def can_read(principal) -> bool:
    if principal.role != "owner":
        return False
    return principal.person or principal.policy.has_scope(READ_SCOPE)


def can_send(principal) -> bool:
    if principal.role != "owner":
        return False
    if principal.person:
        return True
    return principal.policy.trust == "trusted" and principal.policy.has_scope(SEND_SCOPE)


def sender_of(principal) -> str:
    if principal.person:
        return f"person:{principal.user_email or principal.user_id}"
    return f"agent:{principal.connection}"


def _reader(gateway, h):
    principal = require_principal(gateway, h)
    if principal is None:
        return None
    if not can_read(principal):
        send_json(h, 403, {"error": "Only the workspace owner can see live agents"})
        return None
    return principal


def _bridge(gateway, h):
    principal = require_principal(gateway, h)
    if principal is None:
        return None
    if principal.person or not principal.policy.has_scope(PUBLISH_SCOPE):
        send_json(h, 403, {"error": "This connection cannot publish live agents"})
        return None
    if principal.role != "owner":
        send_json(h, 403, {"error": "Only the workspace owner's bridge can publish"})
        return None
    return principal


MAX_STREAMS = 8  # open SSE streams per workspace
_streams: dict = {}
_streams_lock = threading.Lock()


def _host_allowed(gateway, workspace_id, host, principal) -> bool:
    """A host belongs to the first bridge connection that published it, until that
    connection is revoked or expires (then a new bridge may take it over)."""
    owner = open_live(gateway, workspace_id).host_connection(host)
    if not owner or owner == principal.connection_id:
        return True
    return gateway.db.authenticate_connection(owner) is None


def _int(value, default, low, high):
    try:
        return max(low, min(int(value), high))
    except (TypeError, ValueError):
        return default


def publish(gateway, workspace_id, host, payload, principal):
    store = open_live(gateway, workspace_id)
    rev, changed, signals = store.publish(host, payload, principal.connection_id)
    hub.notify(workspace_id)
    for signal in signals:
        try:
            thread = store.thread(signal["thread_id"])
            events.emit(
                gateway.db,
                workspace_id,
                "agent.signal",
                subject=signal["thread_id"],
                actor=principal.connection,
                data={"signal": signal["signal"], "title": thread["title"][:120], "host": host},
            )
        except Exception as exc:  # the mirror is written; an event is a courtesy
            log_failure(logger, "live signal event failed", exc)
        notify.signal(gateway, workspace_id, signal["thread_id"], signal["signal"])
    return rev, changed


def send(gateway, principal, tid, text, confirm_stale=False):
    row = open_live(gateway, principal.workspace_id).send(
        tid, text, sender_of(principal), confirm_stale=confirm_stale
    )
    hub.notify(principal.workspace_id)
    return row


def status_view(gateway, workspace_id):
    store = open_live(gateway, workspace_id)
    return {"rev": store.rev(), "hosts": store.hosts(), "threads": store.threads()}


def _listing(gateway, h):
    principal = _reader(gateway, h)
    if principal is None:
        return
    send_json(h, 200, status_view(gateway, principal.workspace_id))


def _chats(gateway, h):
    principal = _reader(gateway, h)
    if principal is None:
        return
    q = query(h)
    view = q.get("view") if q.get("view") in ("all", "orchestrators", "archived") else "all"
    store = open_live(gateway, principal.workspace_id)
    rev = store.rev()  # before the read: a change after it arrives on the stream
    listing = store.list_threads(
        view=view,
        q=(q.get("q") or "")[:200],
        limit=_int(q.get("limit"), 50, 1, 200),
        offset=_int(q.get("offset"), 0, 0, 1 << 30),
    )
    send_json(h, 200, {"rev": rev, "hosts": store.hosts(), "view": view, **listing})


def _thread(gateway, h):
    principal = _reader(gateway, h)
    if principal is None:
        return
    q = query(h)
    store = open_live(gateway, principal.workspace_id)
    try:
        row = store.thread(q.get("id", ""))
    except Missing:
        send_json(h, 404, {"error": "Not found"})
        return
    fetch = None
    # A read with two idempotent side effects for a signed-in person: the thread's history
    # stays in the mirror a while longer, and an old thread asks its bridge for that history
    # once (a second read reuses the open request).
    if principal.person:
        store.opened(row["id"])
        fetch = store.request_fetch(row["id"], sender_of(principal))
        if fetch and fetch.get("id"):
            hub.notify(principal.workspace_id)
    rev = store.rev()
    after = _int(q.get("after"), 0, 0, 1 << 62)
    items = store.items(
        row["id"], after_rev=after, limit=_int(q.get("limit"), 200, 1, 1000), tail=True
    )
    send_json(
        h,
        200,
        {
            "rev": rev,
            "thread": row,
            "items": items,
            "outbox": store.outbox(row["id"]),
            "fetch": fetch,
        },
    )


def _stream(gateway, h):
    principal = _reader(gateway, h)
    if principal is None:
        return
    q = query(h)
    last = h.headers.get("Last-Event-ID")
    after = _int(last if last else q.get("after"), 0, 0, 1 << 62)
    tid = q.get("thread") or None
    store = open_live(gateway, principal.workspace_id)
    ws = principal.workspace_id
    with _streams_lock:
        if _streams.get(ws, 0) >= MAX_STREAMS:
            send_json(h, 429, {"error": "Too many live streams open"})
            return
        _streams[ws] = _streams.get(ws, 0) + 1
    try:
        _relay(h, store, ws, after, tid)
    finally:
        with _streams_lock:
            _streams[ws] -= 1


def _relay(h, store, ws, after, tid):
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream; charset=utf-8")
    h.send_header("Cache-Control", "no-store")
    h.send_header("X-Accel-Buffering", "no")
    h.end_headers()
    deadline = time.monotonic() + STREAM_MAX_S
    try:
        h.connection.settimeout(10)
        h.wfile.write(b"retry: 2000\n\n")
        h.wfile.flush()
        seen = hub.generation(ws)
        while time.monotonic() < deadline:
            changes = store.changes(after, thread=tid)
            if changes["rev"] > after:
                after = changes["rev"]
                if any(changes[k] for k in ("hosts", "threads", "items", "outbox")):
                    frame = json.dumps(changes, ensure_ascii=False)
                    h.wfile.write(f"id: {after}\nevent: changes\ndata: {frame}\n\n".encode())
                    h.wfile.flush()
                continue  # a capped batch: read the rest before waiting
            fresh = hub.wait(ws, seen, STREAM_PING_S)
            if fresh == seen:
                h.wfile.write(b": ping\n\n")
                h.wfile.flush()
            seen = fresh
    except (OSError, ValueError):
        return
    h.close_connection = True


def _send_route(gateway, h):
    principal = require_principal(gateway, h)
    if principal is None:
        return
    if not can_send(principal):
        send_json(h, 403, {"error": "This connection cannot message agents"})
        return
    try:
        data = read_json(h)
    except ValueError:
        return
    try:
        row = send(
            gateway,
            principal,
            str(data.get("thread") or ""),
            data.get("text"),
            confirm_stale=data.get("confirm_stale") is True,
        )
    except Missing:
        send_json(h, 404, {"error": "Not found"})
        return
    except Stale as exc:
        send_json(h, 409, {"error": str(exc), "code": Stale.code})
        return
    except Invalid as exc:
        send_json(h, 400, {"error": str(exc)})
        return
    send_json(h, 201, {"message": row})


def _owner_write(gateway, h):
    """A signed-in owner, or an owner's trusted token with ``agents:send``; and its body."""
    principal = require_principal(gateway, h)
    if principal is None:
        return None, None
    if not can_send(principal):
        send_json(h, 403, {"error": "This connection cannot change live agents"})
        return None, None
    try:
        data = read_json(h)
    except ValueError:
        return None, None
    if not isinstance(data, dict):
        send_json(h, 400, {"error": "body must be a JSON object"})
        return None, None
    return principal, data


def _cancel_route(gateway, h):
    principal, data = _owner_write(gateway, h)
    if principal is None:
        return
    try:
        row = open_live(gateway, principal.workspace_id).cancel(_int(data.get("id"), 0, 0, 1 << 62))
    except Missing:
        send_json(h, 404, {"error": "Not found or already picked up"})
        return
    hub.notify(principal.workspace_id)
    send_json(h, 200, {"message": row})


def _pin_route(gateway, h):
    principal, data = _owner_write(gateway, h)
    if principal is None:
        return
    try:
        row = open_live(gateway, principal.workspace_id).pin(
            str(data.get("thread") or ""), data.get("pinned") is not False
        )
    except Missing:
        send_json(h, 404, {"error": "Not found"})
        return
    hub.notify(principal.workspace_id)
    send_json(h, 200, {"thread": row})


def _publish_route(gateway, h):
    principal = _bridge(gateway, h)
    if principal is None:
        return
    try:
        data = read_json(h)
    except ValueError:
        return
    host = data.get("host")
    if not isinstance(host, str) or not HOST_RE.match(host):
        send_json(h, 400, {"error": "host must be 1-40 of a-z, 0-9 and -"})
        return
    try:
        if not _host_allowed(gateway, principal.workspace_id, host, principal):
            send_json(h, 403, {"error": "Another bridge publishes this host"})
            return
        rev, changed = publish(gateway, principal.workspace_id, host, data, principal)
    except Invalid as exc:
        send_json(h, 400, {"error": str(exc)})
        return
    send_json(h, 200, {"rev": rev, "changed": changed})


def _outbox(gateway, h):
    principal = _bridge(gateway, h)
    if principal is None:
        return
    q = query(h)
    host = q.get("host", "")
    if not HOST_RE.match(host):
        send_json(h, 400, {"error": "host required"})
        return
    if not _host_allowed(gateway, principal.workspace_id, host, principal):
        send_json(h, 403, {"error": "Another bridge publishes this host"})
        return
    wait_s = _int(q.get("wait"), 0, 0, OUTBOX_MAX_WAIT_S)
    store = open_live(gateway, principal.workspace_id)
    deadline = time.monotonic() + wait_s
    seen = hub.generation(principal.workspace_id)
    while True:
        claimed = store.claim(host)
        if claimed:
            hub.notify(principal.workspace_id)
            break
        left = deadline - time.monotonic()
        if left <= 0:
            break
        seen = hub.wait(principal.workspace_id, seen, min(left, 5))
    send_json(h, 200, {"messages": claimed})


def _ack(gateway, h):
    principal = _bridge(gateway, h)
    if principal is None:
        return
    try:
        data = read_json(h)
    except ValueError:
        return
    host = data.get("host")
    if not isinstance(host, str) or not HOST_RE.match(host):
        send_json(h, 400, {"error": "host required"})
        return
    if not _host_allowed(gateway, principal.workspace_id, host, principal):
        send_json(h, 403, {"error": "Another bridge publishes this host"})
        return
    try:
        row = open_live(gateway, principal.workspace_id).ack(
            host,
            _int(data.get("id"), 0, 0, 1 << 62),
            bool(data.get("ok")),
            str(data.get("detail") or ""),
        )
    except Missing:
        send_json(h, 404, {"error": "Not found"})
        return
    hub.notify(principal.workspace_id)
    send_json(h, 200, {"message": row})


def install(gateway) -> None:
    gateway.add_route("GET", "/api/live", lambda h: _listing(gateway, h))
    gateway.add_route("GET", "/api/live/chats", lambda h: _chats(gateway, h))
    gateway.add_route("GET", "/api/live/thread", lambda h: _thread(gateway, h))
    gateway.add_route("GET", "/api/live/stream", lambda h: _stream(gateway, h))
    gateway.add_route("POST", "/api/live/send", lambda h: _send_route(gateway, h))
    gateway.add_route("POST", "/api/live/cancel", lambda h: _cancel_route(gateway, h))
    gateway.add_route("POST", "/api/live/pin", lambda h: _pin_route(gateway, h))
    gateway.add_route("POST", "/api/live/publish", lambda h: _publish_route(gateway, h))
    gateway.add_route("GET", "/api/live/outbox", lambda h: _outbox(gateway, h))
    gateway.add_route("POST", "/api/live/outbox/ack", lambda h: _ack(gateway, h))
