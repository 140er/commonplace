"""Live mirror of agent threads: hosts, threads, their items and the chat outbox.

One ``live.sqlite3`` per workspace, opened like the chat replies store (encrypted when
the workspace is). Everything here mirrors a source that keeps the full record (a T3
server, a Claude Code transcript); the mirror keeps the newest :data:`KEEP_ITEMS` items
per thread. Every write takes the next ``rev`` from one counter, so a reader holding
``after=<rev>`` gets every host, thread, item and outbox change since, in order.
"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from commonplace import redact
from commonplace.admission import GATE
from mempalace.sqlite_crypto import connect, row_factory

KEEP_ITEMS = 2000  # per thread; older items are dropped from the mirror only
MAX_TEXT = 20_000  # characters kept per item
MAX_TITLE = 300
MAX_MESSAGE = 20_000  # a message sent into a thread
HOST_OFFLINE_S = 90  # a bridge that has not published for this long shows offline
OUTBOX_EXPIRE_S = 24 * 3600  # a queued message no bridge picked up by then fails
FETCH_EXPIRE_S = 600  # a history request no bridge picked up by then fails
FETCH_AGAIN_S = 60  # one open history request per thread within this time
RECLAIM_S = 180  # a claimed message not acknowledged by then is offered again
STATUSES = ("running", "waiting", "idle", "error", "settled", "unknown")
ITEM_KINDS = ("user", "assistant", "reasoning", "tool", "plan", "status", "other")
ITEM_STATES = ("running", "completed", "failed", "")
SIGNALS = ("INFO", "NEEDS-JEFFREY", "DONE")
OUTBOX_STATES = ("queued", "sending", "delivered", "failed", "cancelled")
OUTBOX_KINDS = ("send", "fetch")  # fetch: the bridge publishes an old thread's history
STALE_S = 7 * 86400  # sending into a thread this long silent needs a confirmation
KEEP_OPENED_S = 14 * 86400  # history of an old thread leaves the mirror this long after opening
EXPIRE_EVERY_S = 3600
# A title with one of these words marks an orchestrator (T3's own word for a lead thread).
ORCHESTRATOR_WORDS = ("lead", "orchestrator")
ORCHESTRATOR_RE = re.compile(r"\b(" + "|".join(ORCHESTRATOR_WORDS) + r")\b", re.IGNORECASE)
FETCH_MIN_VERSION = 2  # bridges before this treat every outbox row as a message

_SCHEMA = """
CREATE TABLE IF NOT EXISTS live_counter (one INTEGER PRIMARY KEY CHECK (one = 1), rev INTEGER NOT NULL);
INSERT OR IGNORE INTO live_counter (one, rev) VALUES (1, 0);
CREATE TABLE IF NOT EXISTS live_hosts (
    host TEXT PRIMARY KEY,                    -- e.g. mac, t3code-home
    label TEXT NOT NULL DEFAULT '',
    kinds TEXT NOT NULL DEFAULT '[]',         -- JSON list: t3, claude-code
    connection_id TEXT NOT NULL DEFAULT '',   -- the bridge's connection
    version TEXT NOT NULL DEFAULT '',
    seen_at REAL NOT NULL,
    rev INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS live_threads (
    id TEXT PRIMARY KEY,                      -- <host>/<native id>
    host TEXT NOT NULL,
    native_id TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 't3',        -- t3, claude-code
    project TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unknown',
    detail TEXT NOT NULL DEFAULT '',          -- why waiting, last error class
    can_send INTEGER NOT NULL DEFAULT 0,
    last_text TEXT NOT NULL DEFAULT '',       -- newest assistant or user line, short
    signal TEXT NOT NULL DEFAULT '',          -- INFO, NEEDS-JEFFREY, DONE
    signal_text TEXT NOT NULL DEFAULT '',
    signal_at TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',      -- the source's own time
    archived INTEGER NOT NULL DEFAULT 0,
    rev INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS live_threads_rev ON live_threads(rev);
CREATE INDEX IF NOT EXISTS live_threads_updated ON live_threads(updated_at);
CREATE TABLE IF NOT EXISTS live_items (
    thread_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL DEFAULT 0,       -- the source's order inside the thread
    kind TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL DEFAULT '',
    rev INTEGER NOT NULL,
    PRIMARY KEY (thread_id, item_id)
);
CREATE INDEX IF NOT EXISTS live_items_rev ON live_items(rev);
CREATE INDEX IF NOT EXISTS live_items_thread_rev ON live_items(thread_id, rev);
CREATE INDEX IF NOT EXISTS live_items_order ON live_items(thread_id, ordinal);
CREATE TABLE IF NOT EXISTS live_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id TEXT NOT NULL,
    host TEXT NOT NULL,
    text TEXT NOT NULL,
    sender TEXT NOT NULL,                     -- 'person:<user>' or 'agent:<connection name>'
    state TEXT NOT NULL DEFAULT 'queued',
    detail TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    rev INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS live_outbox_host ON live_outbox(host, state, id);
CREATE INDEX IF NOT EXISTS live_outbox_rev ON live_outbox(rev);
CREATE TABLE IF NOT EXISTS live_pins (
    thread_id TEXT PRIMARY KEY,               -- pinned in Commonplace by the owner
    at REAL NOT NULL
);
"""

# Columns added after the first release, as (table, column, definition).
_ADDED = (
    ("live_threads", "parent", "TEXT NOT NULL DEFAULT ''"),  # thread that started this one
    ("live_threads", "host_pinned", "INTEGER NOT NULL DEFAULT 0"),  # pinned on the host
    ("live_threads", "opened_at", "REAL NOT NULL DEFAULT 0"),  # last read by the owner
    ("live_outbox", "kind", "TEXT NOT NULL DEFAULT 'send'"),
    ("live_hosts", "t3_url", "TEXT NOT NULL DEFAULT ''"),  # where a person opens T3 there
)


def _migrate(conn):
    for table, column, definition in _ADDED:
        names = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in names:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    conn.execute("CREATE INDEX IF NOT EXISTS live_threads_parent ON live_threads(parent)")


class Invalid(ValueError):
    """Bad input; the message is safe to show."""


class Missing(LookupError):
    pass


class Stale(Invalid):
    """The thread has been silent for a week; the sender must confirm."""

    code = "stale"


def _iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _text(value, limit) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False)
    clean, _ = redact.redact(value[: limit * 2])
    return clean[:limit]


def _short(value: str, limit: int = 240) -> str:
    line = " ".join((value or "").split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def signal_of(text: str):
    """(signal, rest) when an assistant message starts with INFO:, NEEDS-JEFFREY: or DONE:."""
    for line in (text or "").splitlines():
        stripped = line.strip().lstrip("*_` ").strip()
        for name in SIGNALS:
            if stripped.upper().startswith(name + ":"):
                return name, stripped[len(name) + 1 :].lstrip("*_` ").strip()
    return None, ""


def thread_id(host: str, native_id: str) -> str:
    return f"{host}/{native_id}"


def _epoch(iso: str) -> float:
    try:
        return datetime.fromisoformat((iso or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _version(value) -> int:
    try:
        return int(str(value or "0").split(".", 1)[0])
    except ValueError:
        return 0


def open_live(gateway, workspace_id: str) -> "LiveStore":
    stores = gateway.__dict__.setdefault("_live_stores", {})
    lock = gateway.__dict__.setdefault("_live_stores_lock", threading.Lock())
    with lock:
        store = stores.get(workspace_id)
        if store is None:
            store = stores[workspace_id] = LiveStore(gateway.supervisor, workspace_id)
        return store


class LiveStore:
    def __init__(self, supervisor, workspace_id):
        self._supervisor = supervisor
        self.workspace_id = workspace_id
        self._lock = threading.RLock()
        self._conn = None
        self._path = None
        self._expired_at = 0.0

    # ── connection ────────────────────────────────────────────────────────
    def _connection(self, *, create=True):
        path = Path(self._supervisor.workspace_dir(self.workspace_id)).resolve() / "live.sqlite3"
        if path != self._path:
            if self._conn is not None:
                self._conn.close()
            self._conn, self._path = None, path
        if not create and not path.is_file():
            return None
        if self._conn is None:
            with GATE.creating(path):
                path.parent.mkdir(parents=True, exist_ok=True)
                conn = connect(str(path), timeout=2, check_same_thread=False, isolation_level=None)
            try:
                conn.row_factory = row_factory
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.executescript(_SCHEMA)
                _migrate(conn)
            except Exception:
                conn.close()
                raise
            self._conn = conn
        return self._conn

    def close(self):
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _next_rev(self, conn) -> int:
        return conn.execute(
            "UPDATE live_counter SET rev = rev + 1 WHERE one = 1 RETURNING rev"
        ).fetchone()["rev"]

    def rev(self) -> int:
        with self._lock:
            conn = self._connection(create=False)
            if conn is None:
                return 0
            return conn.execute("SELECT rev FROM live_counter").fetchone()["rev"]

    # ── publishing (bridge) ───────────────────────────────────────────────
    def publish(self, host: str, payload: dict, connection_id: str, now: float | None = None):
        """Apply one bridge batch. Returns (rev, changes, new_signals)."""
        now = time.time() if now is None else now
        threads = payload.get("threads") or []
        items = payload.get("items") or []
        if not isinstance(threads, list) or not isinstance(items, list):
            raise Invalid("threads and items must be lists")
        if len(threads) > 500 or len(items) > 2000:
            raise Invalid("batch too large")
        signals = []
        changed = {"hosts": 0, "threads": 0, "items": 0, "skipped": 0}
        with self._lock:
            conn = self._connection()
            conn.execute("BEGIN IMMEDIATE")
            try:
                kinds = payload.get("kinds")
                kinds = kinds if isinstance(kinds, list) else []
                rev = self._next_rev(conn)
                conn.execute(
                    "INSERT INTO live_hosts (host,label,kinds,connection_id,version,seen_at,rev,"
                    "t3_url) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(host) DO UPDATE SET "
                    "label=excluded.label, kinds=excluded.kinds, "
                    "connection_id=excluded.connection_id, version=excluded.version, "
                    "seen_at=excluded.seen_at, rev=excluded.rev, t3_url=excluded.t3_url",
                    (
                        host,
                        _text(payload.get("label") or host, 80),
                        json.dumps([k for k in kinds if isinstance(k, str)][:5]),
                        connection_id,
                        _text(payload.get("version"), 40),
                        now,
                        rev,
                        _web_url(payload.get("t3_url")),
                    ),
                )
                changed["hosts"] = 1
                for raw in threads:
                    if self._upsert_thread(conn, host, raw):
                        changed["threads"] += 1
                touched = set()
                for raw in items:
                    result = self._upsert_item(conn, host, raw)
                    if result == "orphan":
                        changed["skipped"] += 1
                        continue
                    if result is None:
                        continue
                    changed["items"] += 1
                    touched.add(result["thread_id"])
                    if result.get("signal"):
                        signals.append(result)
                for tid in touched:
                    self._trim(conn, tid)
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            if now - self._expired_at >= EXPIRE_EVERY_S:
                self._expired_at = now
                self.expire(now)
            return self.rev(), changed, signals

    def _upsert_thread(self, conn, host, raw) -> bool:
        if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not raw["id"]:
            raise Invalid("thread.id required")
        native = raw["id"][:200]
        status = raw.get("status") if raw.get("status") in STATUSES else "unknown"
        row = {
            "id": thread_id(host, native),
            "host": host,
            "native_id": native,
            "source": _text(raw.get("source") or "t3", 20),
            "project": _text(raw.get("project"), 200),
            "title": _text(raw.get("title"), MAX_TITLE),
            "provider": _text(raw.get("provider"), 60),
            "model": _text(raw.get("model"), 80),
            "status": status,
            "detail": _text(raw.get("detail"), 200),
            "can_send": 1 if raw.get("can_send") else 0,
            "started_at": _text(raw.get("started_at"), 40),
            "updated_at": _text(raw.get("updated_at"), 40),
            "archived": 1 if raw.get("archived") else 0,
            "parent": (
                thread_id(host, raw["parent"][:200])
                if isinstance(raw.get("parent"), str) and raw["parent"]
                else ""
            ),
            "host_pinned": 1 if raw.get("pinned") else 0,
        }
        old = conn.execute("SELECT * FROM live_threads WHERE id=?", (row["id"],)).fetchone()
        if old is not None and all(old[k] == v for k, v in row.items()):
            return False
        if row["parent"] and (old is None or old["parent"] != row["parent"]):
            # The parent becomes an orchestrator with its first child: readers must see it.
            if not conn.execute(
                "SELECT 1 FROM live_threads WHERE parent=? AND id<>?", (row["parent"], row["id"])
            ).fetchone():
                conn.execute(
                    "UPDATE live_threads SET rev=? WHERE id=?",
                    (self._next_rev(conn), row["parent"]),
                )
        row["rev"] = self._next_rev(conn)
        cols = ",".join(row)
        conn.execute(
            f"INSERT INTO live_threads ({cols}) VALUES ({','.join('?' * len(row))}) "
            "ON CONFLICT(id) DO UPDATE SET "
            + ",".join(f"{k}=excluded.{k}" for k in row if k != "id"),
            tuple(row.values()),
        )
        return True

    def _upsert_item(self, conn, host, raw):
        if not isinstance(raw, dict):
            raise Invalid("item must be an object")
        native_thread, item_id = raw.get("thread"), raw.get("id")
        if not isinstance(native_thread, str) or not isinstance(item_id, str):
            raise Invalid("item.thread and item.id required")
        tid = thread_id(host, native_thread[:200])
        if conn.execute("SELECT 1 FROM live_threads WHERE id=?", (tid,)).fetchone() is None:
            return "orphan"  # its thread was never published: skip it, keep the rest of the batch
        kind = raw.get("kind") if raw.get("kind") in ITEM_KINDS else "other"
        state = raw.get("state") if raw.get("state") in ITEM_STATES else ""
        ordinal = raw.get("ordinal") if isinstance(raw.get("ordinal"), int) else 0
        row = {
            "thread_id": tid,
            "item_id": item_id[:300],
            "ordinal": ordinal,
            "kind": kind,
            "title": _text(raw.get("title"), MAX_TITLE),
            "text": _text(raw.get("text"), MAX_TEXT),
            "state": state,
            "at": _text(raw.get("at"), 40),
        }
        old = conn.execute(
            "SELECT * FROM live_items WHERE thread_id=? AND item_id=?", (tid, row["item_id"])
        ).fetchone()
        if old is not None and all(old[k] == v for k, v in row.items()):
            return None
        row["rev"] = self._next_rev(conn)
        conn.execute(
            f"INSERT INTO live_items ({','.join(row)}) VALUES ({','.join('?' * len(row))}) "
            "ON CONFLICT(thread_id, item_id) DO UPDATE SET "
            + ",".join(f"{k}=excluded.{k}" for k in row if k not in ("thread_id", "item_id")),
            tuple(row.values()),
        )
        result = {"thread_id": tid, "item_id": row["item_id"], "signal": None}
        if kind in ("assistant", "user") and row["text"]:
            line = _short(row["text"])
            if conn.execute(
                "SELECT 1 FROM live_threads WHERE id=? AND last_text<>?", (tid, line)
            ).fetchone():
                conn.execute(
                    "UPDATE live_threads SET last_text=?, rev=? WHERE id=?",
                    (line, self._next_rev(conn), tid),
                )
        if kind == "assistant" and state != "running":
            name, rest = signal_of(row["text"])
            was = old is not None and old["state"] != "running" and old["text"] == row["text"]
            if name and not was:
                at = row["at"] or _iso()
                conn.execute(
                    "UPDATE live_threads SET signal=?, signal_text=?, signal_at=?, rev=? "
                    "WHERE id=?",
                    (name, _short(rest, 1000), at, self._next_rev(conn), tid),
                )
                result.update(signal=name, text=_short(rest, 1000), at=at)
        return result

    def _trim(self, conn, tid):
        count = conn.execute("SELECT COUNT(*) AS n FROM live_items WHERE thread_id=?", (tid,))
        if count.fetchone()["n"] <= KEEP_ITEMS:
            return
        conn.execute(
            "DELETE FROM live_items WHERE thread_id=? AND item_id IN (SELECT item_id FROM "
            "live_items WHERE thread_id=? ORDER BY ordinal DESC, rev DESC LIMIT -1 OFFSET ?)",
            (tid, tid, KEEP_ITEMS),
        )

    def host_connection(self, host: str) -> str:
        """The connection that first published ``host`` ('' for a new host)."""
        with self._lock:
            conn = self._connection(create=False)
            row = (
                None
                if conn is None
                else conn.execute(
                    "SELECT connection_id FROM live_hosts WHERE host=?", (host,)
                ).fetchone()
            )
        return row["connection_id"] if row else ""

    # ── reading ───────────────────────────────────────────────────────────
    def hosts(self, now: float | None = None) -> list:
        now = time.time() if now is None else now
        with self._lock:
            conn = self._connection(create=False)
            if conn is None:
                return []
            rows = conn.execute("SELECT * FROM live_hosts ORDER BY host").fetchall()
        return [_host(r, now) for r in rows]

    def threads(self, *, include_archived=False, limit=200) -> list:
        with self._lock:
            conn = self._connection(create=False)
            if conn is None:
                return []
            rows = conn.execute(
                "SELECT * FROM live_threads"
                + ("" if include_archived else " WHERE archived=0")
                + " ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            ctx = _context(conn, time.time())
        return [_thread(r, ctx) for r in rows]

    def list_threads(self, *, view="all", q="", limit=50, offset=0, now=None) -> dict:
        """The chat list: a page of threads, newest first, plus the threads that need
        attention (asking for a person, pinned, running) on the first page of ``all``.

        ``view``: ``all`` (not archived), ``orchestrators`` (not archived), ``archived``.
        ``q`` matches title, project, host, model and last line, case-insensitive."""
        now = time.time() if now is None else now
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        with self._lock:
            conn = self._connection(create=False)
            if conn is None:
                return {"attention": [], "threads": [], "total": 0, "next": None, "counts": {}}
            rows = conn.execute("SELECT * FROM live_threads ORDER BY updated_at DESC").fetchall()
            ctx = _context(conn, now)
        threads = [_thread(r, ctx) for r in rows]
        counts = {
            "all": sum(1 for t in threads if not t["archived"]),
            "orchestrators": sum(1 for t in threads if not t["archived"] and t["orchestrator"]),
            "archived": sum(1 for t in threads if t["archived"]),
        }
        if view == "archived":
            threads = [t for t in threads if t["archived"]]
        else:
            threads = [t for t in threads if not t["archived"]]
            if view == "orchestrators":
                threads = [t for t in threads if t["orchestrator"] or t["pinned"]]
        needle = " ".join((q or "").lower().split())
        if needle:
            words = needle.split()
            threads = [
                t
                for t in threads
                if all(
                    w
                    in " ".join(
                        (t["title"], t["project"], t["host"], t["model"], t["last_text"])
                    ).lower()
                    for w in words
                )
            ]
        attention = []
        if view == "all" and not needle:
            attention = sorted(
                (t for t in threads if _attention(t)),
                key=lambda t: (_attention(t), t["updated_at"]),
                reverse=True,
            )[:100]
            shown = {t["id"] for t in attention}
            threads = [t for t in threads if t["id"] not in shown]
        page = threads[offset : offset + limit]
        more = offset + limit < len(threads)
        return {
            "attention": attention if offset == 0 else [],
            "threads": page,
            "total": len(threads),
            "next": offset + limit if more else None,
            "counts": counts,
        }

    def thread(self, tid: str) -> dict:
        with self._lock:
            conn = self._connection(create=False)
            row = (
                None
                if conn is None
                else conn.execute("SELECT * FROM live_threads WHERE id=?", (tid,)).fetchone()
            )
            if row is None:
                raise Missing(tid)
            ctx = _context(conn, time.time())
            data = _thread(row, ctx)
            data["children"] = [
                _thread(r, ctx)
                for r in conn.execute(
                    "SELECT * FROM live_threads WHERE parent=? ORDER BY updated_at DESC LIMIT 50",
                    (tid,),
                ).fetchall()
            ]
            data["items_kept"] = conn.execute(
                "SELECT COUNT(*) AS n FROM live_items WHERE thread_id=?", (tid,)
            ).fetchone()["n"]
        return data

    def opened(self, tid: str, now: float | None = None):
        """The owner opened the thread: its history stays in the mirror a while longer."""
        now = time.time() if now is None else now
        with self._lock:
            conn = self._connection(create=False)
            if conn is not None:
                conn.execute("UPDATE live_threads SET opened_at=? WHERE id=?", (now, tid))

    def pin(self, tid: str, pinned: bool, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        self.thread(tid)
        with self._lock:
            conn = self._connection()
            conn.execute("BEGIN IMMEDIATE")
            try:
                if pinned:
                    conn.execute(
                        "INSERT OR REPLACE INTO live_pins (thread_id, at) VALUES (?,?)", (tid, now)
                    )
                else:
                    conn.execute("DELETE FROM live_pins WHERE thread_id=?", (tid,))
                conn.execute(
                    "UPDATE live_threads SET rev=? WHERE id=?", (self._next_rev(conn), tid)
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return self.thread(tid)

    def expire(self, now: float | None = None) -> int:
        """Drop the mirrored history of old T3 threads nobody opened for a while, but only
        threads their host still lists as idle or failed: it keeps their full record, and
        opening the thread fetches it again. Everything else keeps its history: a settled,
        archived or vanished thread (the bridge reports one the host no longer lists as
        settled) may have no other copy, and a Claude Code transcript cannot be sent again."""
        now = time.time() if now is None else now
        cutoff = now - KEEP_OPENED_S
        with self._lock:
            conn = self._connection(create=False)
            if conn is None:
                return 0
            return conn.execute(
                "DELETE FROM live_items WHERE thread_id IN (SELECT id FROM live_threads "
                "WHERE source='t3' AND status IN ('idle','error') AND updated_at<? AND opened_at<?)",
                (_iso(cutoff), cutoff),
            ).rowcount

    def request_fetch(self, tid: str, sender: str, now: float | None = None) -> dict | None:
        """Ask the thread's bridge for its history when the mirror holds none.

        Returns the open request, or None when nothing is needed. A bridge too old to
        understand the request is never asked (it would deliver it as a message)."""
        now = time.time() if now is None else now
        thread = self.thread(tid)
        if thread["items_kept"] or thread["source"] != "t3":
            return None
        with self._lock:
            conn = self._connection()
            host = conn.execute(
                "SELECT version FROM live_hosts WHERE host=?", (thread["host"],)
            ).fetchone()
            if host is None or _version(host["version"]) < FETCH_MIN_VERSION:
                return {"kind": "fetch", "thread": tid, "state": "failed", "detail": "old bridge"}
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM live_outbox WHERE thread_id=? AND kind='fetch' AND "
                    "(state IN ('queued','sending') OR (state='delivered' AND updated_at>?)) "
                    "ORDER BY id DESC LIMIT 1",
                    (tid, now - FETCH_AGAIN_S),
                ).fetchone()
                if row is None:
                    row = conn.execute(
                        "INSERT INTO live_outbox (thread_id,host,text,sender,state,created_at,"
                        "updated_at,rev,kind) VALUES (?,?,'',?,'queued',?,?,?,'fetch') "
                        "RETURNING *",
                        (tid, thread["host"], sender[:120], now, now, self._next_rev(conn)),
                    ).fetchone()
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return _outbox(row)

    def items(self, tid: str, *, after_rev=0, limit=200, tail=False) -> list:
        """Items of a thread in source order. ``tail`` returns the newest ``limit``."""
        limit = max(1, min(int(limit), 1000))
        with self._lock:
            conn = self._connection(create=False)
            if conn is None:
                return []
            if tail:
                rows = conn.execute(
                    "SELECT * FROM (SELECT * FROM live_items WHERE thread_id=? AND rev>? "
                    "ORDER BY ordinal DESC, rev DESC LIMIT ?) ORDER BY ordinal, rev",
                    (tid, after_rev, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM live_items WHERE thread_id=? AND rev>? ORDER BY rev LIMIT ?",
                    (tid, after_rev, limit),
                ).fetchall()
        return [_item(r) for r in rows]

    def changes(self, after_rev: int, *, thread: str | None = None, limit=500, now=None):
        """Everything changed after ``after_rev``: hosts, threads, items (one thread or none)
        and outbox rows, each list in rev order."""
        now = time.time() if now is None else now
        with self._lock:
            conn = self._connection(create=False)
            if conn is None:
                return {"rev": 0, "hosts": [], "threads": [], "items": [], "outbox": []}
            rev = conn.execute("SELECT rev FROM live_counter").fetchone()["rev"]
            hosts = conn.execute(
                "SELECT * FROM live_hosts WHERE rev>? ORDER BY rev", (after_rev,)
            ).fetchall()
            threads = conn.execute(
                "SELECT * FROM live_threads WHERE rev>? ORDER BY rev LIMIT ?", (after_rev, limit)
            ).fetchall()
            items = (
                conn.execute(
                    "SELECT * FROM live_items WHERE thread_id=? AND rev>? ORDER BY rev LIMIT ?",
                    (thread, after_rev, limit),
                ).fetchall()
                if thread
                else []
            )
            ctx = _context(conn, now)
            outbox = conn.execute(
                "SELECT * FROM live_outbox WHERE rev>?"
                + (" AND thread_id=?" if thread else "")
                + " ORDER BY rev LIMIT ?",
                (after_rev, thread, limit) if thread else (after_rev, limit),
            ).fetchall()
        capped = [len(threads), len(items), len(outbox)]
        if max(capped) >= limit:
            # Some list was cut: report the highest rev every list fully covers.
            tops = [rows[-1]["rev"] for rows in (threads, items, outbox) if len(rows) >= limit]
            rev = min(tops)
            threads = [r for r in threads if r["rev"] <= rev]
            items = [r for r in items if r["rev"] <= rev]
            outbox = [r for r in outbox if r["rev"] <= rev]
            hosts = [r for r in hosts if r["rev"] <= rev]
        return {
            "rev": rev,
            "hosts": [_host(r, now) for r in hosts],
            "threads": [_thread(r, ctx) for r in threads],
            "items": [_item(r) for r in items],
            "outbox": [_outbox(r) for r in outbox],
        }

    # ── chat outbox ───────────────────────────────────────────────────────
    def send(
        self, tid: str, text: str, sender: str, now: float | None = None, confirm_stale=False
    ) -> dict:
        now = time.time() if now is None else now
        if not isinstance(text, str) or not text.strip():
            raise Invalid("text required")
        if len(text) > MAX_MESSAGE:
            raise Invalid(f"at most {MAX_MESSAGE} characters")
        thread = self.thread(tid)
        if not thread["can_send"]:
            raise Invalid("this thread does not accept messages")
        updated = _epoch(thread["updated_at"])
        silent = now - updated if updated else 0.0  # no readable time: not known to be stale
        if silent >= STALE_S and not confirm_stale:
            raise Stale(f"this thread has been silent for {int(silent // 86400)} days; confirm")
        with self._lock:
            conn = self._connection()
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "INSERT INTO live_outbox (thread_id,host,text,sender,state,created_at,"
                    "updated_at,rev) VALUES (?,?,?,?,'queued',?,?,?) RETURNING *",
                    (tid, thread["host"], text, sender[:120], now, now, self._next_rev(conn)),
                ).fetchone()
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return _outbox(row)

    def claim(self, host: str, now: float | None = None) -> list:
        """Queued messages for ``host``, marked sending. Expired ones fail first."""
        now = time.time() if now is None else now
        with self._lock:
            conn = self._connection(create=False)
            if conn is None:
                return []
            conn.execute("BEGIN IMMEDIATE")
            try:
                found = conn.execute(
                    "SELECT version FROM live_hosts WHERE host=?", (host,)
                ).fetchone()
                fetches = found is not None and _version(found["version"]) >= FETCH_MIN_VERSION
                for row in conn.execute(
                    "SELECT id FROM live_outbox WHERE host=? AND state IN ('queued','sending') "
                    "AND created_at<CASE kind WHEN 'fetch' THEN ? ELSE ? END",
                    (host, now - FETCH_EXPIRE_S, now - OUTBOX_EXPIRE_S),
                ).fetchall():
                    conn.execute(
                        "UPDATE live_outbox SET state='failed', detail='not delivered in time', "
                        "updated_at=?, rev=? WHERE id=?",
                        (now, self._next_rev(conn), row["id"]),
                    )
                # A message claimed but not acknowledged for RECLAIM_S is offered again (the
                # bridge restarted); longer than one delivery attempt, so a slow send is not
                # delivered twice.
                rows = conn.execute(
                    "SELECT * FROM live_outbox WHERE host=? AND (state='queued' OR "
                    "(state='sending' AND updated_at<?))"
                    + ("" if fetches else " AND kind='send'")
                    + " ORDER BY id LIMIT 20",
                    (host, now - RECLAIM_S),
                ).fetchall()
                claimed = []
                for row in rows:
                    updated = conn.execute(
                        "UPDATE live_outbox SET state='sending', updated_at=?, rev=? WHERE id=? "
                        "RETURNING *",
                        (now, self._next_rev(conn), row["id"]),
                    ).fetchone()
                    claimed.append(_outbox(updated, with_native=True))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return claimed

    def ack(self, host: str, outbox_id: int, ok: bool, detail: str = "", now=None) -> dict:
        now = time.time() if now is None else now
        with self._lock:
            conn = self._connection(create=False)
            if conn is None:
                raise Missing(str(outbox_id))
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "UPDATE live_outbox SET state=?, detail=?, updated_at=?, rev=? "
                    "WHERE id=? AND host=? AND state IN ('queued','sending') RETURNING *",
                    (
                        "delivered" if ok else "failed",
                        _text(detail, 300),
                        now,
                        self._next_rev(conn),
                        outbox_id,
                        host,
                    ),
                ).fetchone()
                conn.execute("COMMIT" if row is not None else "ROLLBACK")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        if row is None:
            raise Missing(str(outbox_id))
        return _outbox(row)

    def cancel(self, outbox_id: int, now: float | None = None) -> dict:
        """Withdraw a message no bridge has picked up yet."""
        now = time.time() if now is None else now
        with self._lock:
            conn = self._connection(create=False)
            if conn is None:
                raise Missing(str(outbox_id))
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "UPDATE live_outbox SET state='cancelled', updated_at=?, rev=? "
                    "WHERE id=? AND kind='send' AND state='queued' RETURNING *",
                    (now, self._next_rev(conn), outbox_id),
                ).fetchone()
                conn.execute("COMMIT" if row is not None else "ROLLBACK")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        if row is None:
            raise Missing(str(outbox_id))
        return _outbox(row)

    def outbox(self, tid: str, limit=20) -> list:
        with self._lock:
            conn = self._connection(create=False)
            if conn is None:
                return []
            rows = conn.execute(
                "SELECT * FROM (SELECT * FROM live_outbox WHERE thread_id=? AND kind='send' "
                "ORDER BY id DESC LIMIT ?) ORDER BY id",
                (tid, limit),
            ).fetchall()
        return [_outbox(r) for r in rows]


def _web_url(value) -> str:
    """An http(s) link to show a person, or ''."""
    if not isinstance(value, str) or len(value) > 300:
        return ""
    value = value.strip()
    return value if value.startswith(("https://", "http://")) and " " not in value else ""


def _host(row, now) -> dict:
    return {
        "t3_url": row["t3_url"],
        "host": row["host"],
        "label": row["label"],
        "kinds": json.loads(row["kinds"] or "[]"),
        "version": row["version"],
        "seen_at": _iso(row["seen_at"]),
        "online": now - row["seen_at"] <= HOST_OFFLINE_S,
        "rev": row["rev"],
    }


def _offline(conn, now) -> set:
    return {
        r["host"]
        for r in conn.execute(
            "SELECT host FROM live_hosts WHERE seen_at < ?", (now - HOST_OFFLINE_S,)
        ).fetchall()
    }


def _context(conn, now) -> dict:
    """What a thread row alone does not say: offline hosts, parents of other threads, pins."""
    return {
        "offline": _offline(conn, now),
        "parents": {
            r["parent"]
            for r in conn.execute(
                "SELECT DISTINCT parent FROM live_threads WHERE parent<>''"
            ).fetchall()
        },
        "pins": {r["thread_id"] for r in conn.execute("SELECT thread_id FROM live_pins")},
    }


def _attention(thread) -> int:
    """Rank for the top of the chat list: asks for a person > pinned > running > none."""
    if thread["signal"] == "NEEDS-JEFFREY":
        return 3
    if thread["pinned"]:
        return 2
    if thread["status"] in ("running", "waiting"):
        return 1
    return 0


def _thread(row, ctx=None) -> dict:
    ctx = ctx or {}
    offline = ctx.get("offline") or ()
    data = dict(row)
    data.pop("opened_at", None)
    host_pinned = bool(data.pop("host_pinned", 0))
    data["parent"] = data.get("parent") or ""
    data["pinned"] = host_pinned or data["id"] in (ctx.get("pins") or ())
    data["orchestrator"] = data["id"] in (ctx.get("parents") or ()) or bool(
        ORCHESTRATOR_RE.search(data.get("title") or "")
    )
    data["can_send"] = bool(data["can_send"])
    data["archived"] = bool(data["archived"])
    if data["host"] in offline and data["status"] in ("running", "waiting"):
        # Nobody reports this thread any more; its last state cannot be trusted.
        data["status"], data["detail"] = "unknown", "host offline"
    return data


def _item(row) -> dict:
    data = dict(row)
    data.pop("thread_id", None)
    data["thread"] = row["thread_id"]
    data["id"] = data.pop("item_id")
    return data


def _outbox(row, with_native=False) -> dict:
    data = {
        "id": row["id"],
        "thread": row["thread_id"],
        "text": row["text"],
        "sender": row["sender"],
        "kind": row["kind"],
        "state": row["state"],
        "detail": row["detail"],
        "at": _iso(row["created_at"]),
        "rev": row["rev"],
    }
    if with_native:
        data["native_thread"] = row["thread_id"].split("/", 1)[1]
    return data
