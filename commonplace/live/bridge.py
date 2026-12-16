"""Live bridge: publish this host's agent threads to Commonplace and deliver messages into them.

Standard library only, so it runs from a copied file on any host (``python3 -I bridge.py``).
Outbound HTTPS only; nothing listens. Sources:

* **T3** - reads ``/api/orchestration/shell`` (every thread and its status) and
  ``/api/orchestration/threads/<id>/bounded`` (messages, reasoning, tool calls) from the local
  T3 server with a scoped session token it issues itself (``t3 auth session issue``), and
  delivers queued chat messages with ``t3 thread send``. Every thread is published as a
  list entry; messages only for threads touched in the last three days, running, or asked
  for from Commonplace (a ``fetch`` row in the outbox, when someone opens an old chat).
* **Claude Code** - follows ``~/.claude/projects/*/*.jsonl`` transcripts of sessions not run by
  T3 (``entrypoint`` other than ``sdk-ts``). Read-only: those sessions cannot take messages.

Configuration comes from the environment (an ``env`` file the service loads):

    COMMONPLACE_URL            https://app.cmmn.dev
    COMMONPLACE_LIVE_TOKEN     a connection token with scope agents:publish
    COMMONPLACE_LIVE_HOST      host id, e.g. mac or t3code-home
    COMMONPLACE_LIVE_LABEL     shown name (default: the host id)
    COMMONPLACE_LIVE_T3        T3 CLI command (default: t3; e.g. t3-mac)
    COMMONPLACE_LIVE_T3_HOME   T3 data dir for the runtime state (default: $T3CODE_HOME or ~/.t3)
    COMMONPLACE_LIVE_CLAUDE    1 to follow Claude Code transcripts (default 1)
    COMMONPLACE_LIVE_T3_URL    optional: where a person opens this host's T3 ("Verder in T3")
"""

from __future__ import annotations

import glob
import hashlib
import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

VERSION = "2"  # 2: every thread listed, history on request (outbox kind "fetch")
POLL_S = 1.0
HEARTBEAT_S = 30.0
THREAD_WINDOW_S = 3 * 86400  # follow the messages of threads touched in the last three days
SHELL_TIMEOUT_S = 90  # the thread list of a busy T3 server can take a while
SHELL_SPACING = 2  # wait at least this many times the last read's duration between reads
WANTED_S = 6 * 3600  # follow an older thread's messages this long after it was asked for
MAX_THREAD_ROWS = 400  # thread rows per publish request (the hub takes 500)
CLAUDE_WINDOW_S = 6 * 3600  # follow Claude Code transcripts touched in the last six hours
CLAUDE_RUNNING_S = 45  # a transcript written this recently is a running session
MAX_TEXT = 8000
MAX_BATCH_BYTES = 384 << 10  # well under the hub's 1 MiB request cap
MAX_POSTS = 64  # publish requests per tick, including splits of a refused batch
MAX_BACKLOG = 20_000  # unpublished rows kept for retry
MAX_SENT = 50_000  # digests kept before pruning
MAX_READ = 4 << 20  # bytes of one transcript read per tick
T3_TOKEN_TTL = "30d"

log = logging.getLogger("commonplace.live.bridge")


# ── HTTP ──────────────────────────────────────────────────────────────────
class HttpError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {body[:200]}")
        self.status = status


def _request(url, *, method="GET", token=None, body=None, headers=None, timeout=30):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", f"commonplace-live-bridge/{VERSION}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise HttpError(exc.code, exc.read().decode("utf-8", "replace")) from None
    return json.loads(raw) if raw else {}


# ── T3 ────────────────────────────────────────────────────────────────────
def _status(thread: dict) -> tuple[str, str]:
    """Commonplace status and detail for a T3 shell thread."""
    if thread.get("settledAt") or thread.get("archivedAt"):
        return "settled", ""
    if thread.get("pendingRuntimeRequest"):
        request = thread["pendingRuntimeRequest"]
        kind = request.get("type") or request.get("kind") or "input"
        return "waiting", f"waiting for {kind}".replace("_", " ")
    if thread.get("blockedOnThreadWait"):
        return "waiting", "waiting on another thread"
    status = thread.get("status") or ""
    if status in ("running", "starting", "queued", "preparing") or thread.get("activeRunId"):
        return "running", ""
    if status == "waiting":
        return "waiting", ""
    if status == "failed":
        return "error", thread.get("lastErrorClass") or ""
    if thread.get("usageLimitResetAt"):
        return "error", "usage limit"
    return "idle", "" if status in ("completed", "idle", "") else status


def _short(text, limit=MAX_TEXT):
    text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def t3_item(entry: dict) -> dict | None:
    """One Commonplace item from a T3 visible turn item, or None to skip it."""
    it = entry.get("item") or {}
    kind_of = it.get("type")
    state = {"running": "running", "completed": "completed", "failed": "failed"}.get(
        it.get("status") or "", ""
    )
    if it.get("streaming"):
        state = "running"
    title, text, kind = it.get("title") or "", "", "other"
    if kind_of == "user_message":
        kind, text = "user", it.get("text") or ""
    elif kind_of == "assistant_message":
        kind, text = "assistant", it.get("text") or ""
    elif kind_of == "reasoning":
        kind, text = "reasoning", it.get("text") or ""
    elif kind_of == "command_execution":
        kind, title = "tool", title or "Command"
        text = it.get("input") or ""
        if it.get("output"):
            text += "\n" + it["output"]
        if it.get("outputIndicatesFailure"):
            state = "failed"
    elif kind_of == "file_change":
        kind, title = "tool", title or "Edit"
        text = f"{it.get('fileName', '')} +{it.get('additions', 0)} -{it.get('deletions', 0)}"
    elif kind_of in ("file_search", "web_search"):
        kind, title = "tool", title or kind_of.replace("_", " ").capitalize()
        text = it.get("pattern") or " ".join(it.get("patterns") or [])
    elif kind_of in ("proposed_plan", "todo_list"):
        kind, title = "plan", title or "Plan"
        text = it.get("markdown") or "\n".join(
            f"[{s.get('status', '')}] {s.get('step') or s.get('text') or ''}"
            for s in it.get("steps") or []
        )
    elif kind_of in ("approval_request", "user_input_request"):
        kind, title = "status", title or "Waiting for approval"
        text = it.get("prompt") or json.dumps(it.get("questions") or "", ensure_ascii=False)
    elif kind_of in ("system_notice", "run_interrupt_request", "run_interrupt_result"):
        kind, text = "status", it.get("message") or ""
    elif kind_of == "error":
        kind, title, state = "status", "Error", "failed"
        failure = it.get("failure") or {}
        text = failure.get("message") or failure.get("detail") or json.dumps(failure)[:500]
    elif kind_of in ("checkpoint", "compaction", "handoff", "notification", "secret_request"):
        return None
    else:
        kind, title = "tool", title or (kind_of or "Tool").replace("_", " ")
        for key in ("input", "text", "message", "arguments", "query"):
            if it.get(key):
                text = it[key] if isinstance(it[key], str) else json.dumps(it[key])
                break
    if not text and kind in ("assistant", "user", "reasoning"):
        return None
    return {
        "thread": it.get("threadId") or entry.get("sourceThreadId"),
        "id": it.get("id") or entry.get("sourceItemId"),
        "ordinal": int(entry.get("position", it.get("ordinal", 0)) or 0),
        "kind": kind,
        "title": _short(title, 200),
        "text": _short(text),
        "state": state,
        "at": it.get("startedAt") or it.get("updatedAt") or "",
    }


class T3Source:
    def __init__(self, cli: str, home: str, state_dir=None):
        self.state_dir = Path(state_dir or Path.home() / ".commonplace" / "live")
        self.cli = shlex.split(cli)
        self.home = Path(home).expanduser()
        self.token = None
        self.origin = None
        self.projects: dict = {}
        self.seen_updated: dict = {}
        self.wanted: dict = {}  # thread id -> when Commonplace asked for its history
        self._wanted_lock = threading.Lock()  # fetch() runs on the delivery thread
        self._shell_at = 0.0  # when the last thread list read started
        self._shell_cost = 0.0  # how long it took
        self._last_threads: list = []
        # thread id -> last row sent, to settle vanished threads; on disk so a thread that
        # vanished while the bridge was down is settled after a restart too.
        self.published: dict = self._load_published()

    def _published_file(self) -> Path:
        return self.state_dir / "t3-published.json"

    def _load_published(self) -> dict:
        try:
            data = json.loads(self._published_file().read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _state_file(self) -> Path:
        return self.state_dir / "t3-session.json"

    def _runtime_origin(self):
        state = self.home / "userdata" / "server-runtime.json"
        try:
            origin = json.loads(state.read_text())["origin"]
        except (OSError, ValueError, KeyError):
            return None
        host = urllib.parse.urlsplit(origin).hostname or ""
        # The session token only ever goes to this machine's own T3 server.
        return origin if host in ("127.0.0.1", "localhost", "::1") else None

    def _issue(self):
        out = subprocess.run(
            [
                *self.cli,
                "auth",
                "session",
                "issue",
                "--scope",
                "orchestration:read",
                "--ttl",
                T3_TOKEN_TTL,
                "--label",
                "commonplace live bridge",
                "--token-only",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        token = out.stdout.strip()
        if out.returncode != 0 or not token:
            raise RuntimeError(f"t3 auth session issue failed: {out.stderr.strip()[:300]}")
        path = self._state_file()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump({"token": token, "issued_at": time.time()}, fh)
        return token

    def _token(self, fresh=False):
        if self.token and not fresh:
            return self.token
        if not fresh:
            try:
                saved = json.loads(self._state_file().read_text())
                if time.time() - saved["issued_at"] < 25 * 86400:
                    self.token = saved["token"]
                    return self.token
            except (OSError, ValueError, KeyError):
                pass
        self.token = self._issue()
        return self.token

    def _get(self, path, timeout=20):
        self.origin = self._runtime_origin() or self.origin
        if not self.origin:
            raise RuntimeError("T3 server is not running")
        headers = {"x-t3-orchestration-protocol": "2"}
        try:
            return _request(
                self.origin + path, token=self._token(), headers=headers, timeout=timeout
            )
        except HttpError as exc:
            if exc.status not in (401, 403):
                raise
            return _request(
                self.origin + path, token=self._token(fresh=True), headers=headers, timeout=timeout
            )

    def poll(self, now: float):
        """(threads, items) changed since the last poll.

        The thread list of a big T3 server is megabytes; while it is slow to read, read it
        less often (the last list stands in, with no new items)."""
        slow = self._shell_cost >= 1.0
        if self._last_threads and slow and now - self._shell_at < SHELL_SPACING * self._shell_cost:
            return list(self._last_threads), []
        started = time.monotonic()
        self._shell_at = now
        try:
            shell = self._get("/api/orchestration/shell", timeout=SHELL_TIMEOUT_S)
        finally:
            self._shell_cost = time.monotonic() - started
        self.projects = {p["id"]: p.get("title") or "" for p in shell.get("projects") or []}
        threads, items = [], []
        for t in shell.get("threads") or []:
            if t.get("deletedAt"):
                continue
            updated = t.get("updatedAt") or ""
            status, detail = _status(t)
            model = (t.get("modelSelection") or {}).get("model") or ""
            lineage = t.get("lineage") or {}
            parent = (
                lineage.get("parentThreadId") or ""
                if lineage.get("relationshipToParent") == "subagent"
                else ""
            )
            threads.append(
                {
                    "id": t["id"],
                    "source": "t3",
                    "project": self.projects.get(t.get("projectId"), ""),
                    "title": t.get("title") or "",
                    "provider": t.get("providerInstanceId") or "",
                    "model": model,
                    "status": status,
                    "detail": detail,
                    "can_send": True,
                    "started_at": t.get("createdAt") or "",
                    "updated_at": updated,
                    "archived": bool(t.get("archivedAt")),
                    "parent": parent,
                    "pinned": bool(t.get("pinnedAt")),
                }
            )
            with self._wanted_lock:
                asked = self.wanted.get(t["id"], 0)
            follow = (
                status in ("running", "waiting")
                or _age(updated, now) <= THREAD_WINDOW_S
                or now - asked <= WANTED_S
            )
            if not follow or self.seen_updated.get(t["id"]) == updated:
                continue
            try:
                items.extend(self.items(t["id"]))
                self.seen_updated[t["id"]] = updated
            except (HttpError, OSError, ValueError) as exc:
                log.warning("thread %s: %s", t["id"], exc)
        alive = {t["id"] for t in shell.get("threads") or []}
        self.seen_updated = {k: v for k, v in self.seen_updated.items() if k in alive}
        with self._wanted_lock:
            self.wanted = {k: v for k, v in self.wanted.items() if now - v <= WANTED_S}
        current = {t["id"]: t for t in threads}
        for gone in set(self.published) - set(current):
            # Deleted, or older than the window: its last state must not stay "running".
            threads.append({**self.published[gone], "status": "settled", "detail": ""})
        # Saved only when the set changes: settling a vanished thread needs its row's id and
        # labels, not its latest status.
        if set(current) != set(self.published):
            try:
                _write_private(self._published_file(), json.dumps(current))
            except OSError as exc:
                log.warning("could not save published threads: %s", exc)
        self.published = current
        self._last_threads = list(current.values())
        return threads, items

    def items(self, native_id):
        path = "/api/orchestration/threads/" + urllib.parse.quote(native_id, safe="") + "/bounded"
        snap = self._get(path)
        out = []
        for entry in (snap.get("projection") or {}).get("visibleTurnItems") or []:
            item = t3_item(entry)
            if item and item["id"]:
                item["thread"] = native_id
                out.append(item)
        return out

    def fetch(self, native_id: str, now: float | None = None):
        """An old thread's history, asked for from Commonplace; followed a while after."""
        with self._wanted_lock:
            self.wanted[native_id] = time.time() if now is None else now
        return self.items(native_id)

    def send(self, native_id: str, text: str):
        try:
            out = subprocess.run(
                [*self.cli, "thread", "send", native_id, "-"],
                input=text,
                capture_output=True,
                text=True,
                timeout=60,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                "no answer from T3 in 60 s; it may still arrive, check the thread"
            ) from None
        if out.returncode != 0:
            raise RuntimeError((out.stderr or out.stdout).strip()[:300] or "t3 thread send failed")


def _age(iso: str, now: float) -> float:
    if not iso:
        return float("inf")
    try:
        from datetime import datetime

        return now - datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return float("inf")


# ── Claude Code transcripts ───────────────────────────────────────────────
class ClaudeSource:
    """Standalone Claude Code sessions (desktop app, terminal), read from their transcripts."""

    def __init__(self, root: str = "~/.claude/projects"):
        self.root = Path(root).expanduser()
        self.files: dict = {}  # path -> {offset, session, skip, title, project, items}
        self.now = time.time()

    def poll(self, now: float):
        self.now = now
        threads, items, seen = [], [], set()
        for name in glob.glob(str(self.root / "*" / "*.jsonl")):
            path = Path(name)
            try:
                stat = path.stat()
            except OSError:
                continue
            if now - stat.st_mtime > CLAUDE_WINDOW_S:
                continue
            seen.add(name)
            state = self.files.setdefault(
                name,
                {
                    "offset": 0,
                    "session": path.stem,
                    "skip": None,
                    "title": "",
                    "project": "",
                    "n": 0,
                    "mtime": 0,
                },
            )
            if state["skip"] is True:
                continue  # a T3 session: the T3 source covers it
            if state["skip"] == "unknown":  # gave up waiting for an entrypoint
                if stat.st_size == state.get("checked_size"):
                    continue
                state["skip"], state["first_seen"] = None, now  # it grew: look again
            fresh = []
            unchanged = state["skip"] is None and state.get("checked_size") == stat.st_size
            if unchanged and now - state.setdefault("first_seen", now) > 600:
                state["skip"] = "unknown"  # 10 min without an entrypoint: an old format
                continue
            if stat.st_size > state["offset"] and not unchanged:
                fresh = self._read(path, state)
                state["checked_size"] = stat.st_size  # only after a read that worked
            if state["skip"] is not False:
                continue  # a T3 session, or not yet known whether it is one
            running = now - stat.st_mtime < CLAUDE_RUNNING_S
            if fresh or state["mtime"] != stat.st_mtime or state.get("was_running") != running:
                state["mtime"], state["was_running"] = stat.st_mtime, running
                threads.append(
                    {
                        "id": "cc:" + state["session"],
                        "source": "claude-code",
                        "project": state["project"],
                        "title": state["title"] or state["project"] or state["session"][:8],
                        "provider": "claude-code",
                        "model": state.get("model", ""),
                        "status": "running" if running else "idle",
                        "can_send": False,
                        "updated_at": time.strftime(
                            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(stat.st_mtime)
                        ),
                    }
                )
                items.extend(fresh)
        self.files = {k: v for k, v in self.files.items() if k in seen}
        return threads, items

    def _read(self, path: Path, state: dict):
        out = []
        with path.open("rb") as fh:
            fh.seek(state["offset"])
            data = fh.read(MAX_READ)
        end = data.rfind(b"\n")
        if end < 0:
            if len(data) >= MAX_READ:  # one line longer than a read: skip it
                state["offset"] += len(data)
            return out
        state["offset"] += end + 1
        start = state["offset"] - end - 1
        for raw in data[: end + 1].splitlines():
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if state["skip"] is None and rec.get("entrypoint"):
                state["skip"] = rec["entrypoint"] == "sdk-ts"  # T3 runs it; the T3 source covers it
                if state["skip"]:
                    return []
            if rec.get("cwd") and not state["project"]:
                state["project"] = Path(rec["cwd"]).name
            if rec.get("type") == "summary" and rec.get("summary"):
                state["title"] = rec["summary"][:200]
            if rec.get("type") not in ("user", "assistant") or rec.get("isSidechain"):
                continue
            msg = rec.get("message") or {}
            if msg.get("model"):
                state["model"] = msg["model"]
            content = msg.get("content")
            blocks = (
                [{"type": "text", "text": content}] if isinstance(content, str) else content or []
            )
            for index, block in enumerate(blocks):
                item = self._block(rec, block, index)
                if item is None:
                    continue
                state["n"] += 1
                item.update(thread="cc:" + state["session"], ordinal=state["n"])
                if item["kind"] == "user" and not state["title"]:
                    state["title"] = " ".join(item["text"].split())[:120]
                out.append(item)
        if state["skip"] is None:  # no entrypoint yet: read these lines again next time
            state.setdefault("first_seen", self.now)
            state["offset"], state["n"] = start, 0
            return []
        return out

    @staticmethod
    def _block(rec, block, index):
        if not isinstance(block, dict):
            return None
        uid = f"{rec.get('uuid', '')}:{index}"
        at = rec.get("timestamp") or ""
        kind = block.get("type")
        if kind == "text" and block.get("text"):
            text = block["text"]
            if rec["type"] == "user" and (text.startswith("<") or rec.get("isMeta")):
                return None  # hook output, command wrappers
            role = "user" if rec["type"] == "user" else "assistant"
            return {
                "id": uid,
                "kind": role,
                "text": _short(text),
                "state": "completed",
                "at": at,
                "title": "",
            }
        if kind == "tool_use":
            args = block.get("input") or {}
            brief = (
                args.get("command")
                or args.get("file_path")
                or args.get("pattern")
                or json.dumps(args)
            )
            return {
                "id": block.get("id") or uid,
                "kind": "tool",
                "title": block.get("name") or "Tool",
                "text": _short(str(brief), 2000),
                "state": "completed",
                "at": at,
            }
        if kind == "thinking" and block.get("thinking"):
            return {
                "id": uid,
                "kind": "reasoning",
                "text": _short(block["thinking"]),
                "state": "completed",
                "at": at,
                "title": "Thinking",
            }
        return None


# ── bridge ────────────────────────────────────────────────────────────────
class Bridge:
    def __init__(self, hub, token, host, label="", t3=None, claude=None, state_dir=None, t3_url=""):
        self.hub = hub.rstrip("/")
        self.t3_url = t3_url
        self.token = token
        self.host = host
        self.label = label or host
        self.t3 = t3
        self.claude = claude
        self.sent: dict = {}  # (kind, id) -> digest of what the hub has
        # Rows read from a source but not yet accepted by the hub. Sources move their own
        # cursors as they read, so a failed publish keeps its rows here and retries them.
        self.backlog: dict = {}
        self.chunk_rows = 500  # items per publish request; shrinks while a bad row is isolated
        # outbox id -> [ok, detail] (None while sending), kept on disk so a re-offered message
        # is never sent twice, not even across a restart.
        self.delivered_file = (
            Path(state_dir or Path.home() / ".commonplace" / "live") / "delivered.json"
        )
        self.delivered: dict = self._load_delivered()
        self.last_publish = 0.0
        self.stop = threading.Event()
        # History fetched by the delivery thread, handed to the publishing thread.
        self._fetched: list = []
        self._fetched_lock = threading.Lock()

    def _load_delivered(self) -> dict:
        try:
            data = json.loads(self.delivered_file.read_text())
            return {int(k): v for k, v in data.items()} if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_delivered(self):
        while len(self.delivered) > 1000:
            self.delivered.pop(next(iter(self.delivered)))
        _write_private(self.delivered_file, json.dumps(self.delivered))

    def _digest(self, row):
        return hashlib.sha1(json.dumps(row, sort_keys=True).encode()).hexdigest()

    def _queue(self, kind, rows, key, force=False):
        """Rows the hub does not have yet; ``force`` also resends what it had (the hub
        dropped an old thread's history from its mirror and asked for it again)."""
        for row in rows:
            k = (kind, key(row))
            digest = self._digest(row)
            if force or self.sent.get(k) != digest:
                self.backlog.pop(k, None)  # a newer version goes to the end
                self.backlog[k] = (digest, row)

    def _trim_backlog(self):
        """Keep the backlog bounded while the hub is unreachable: drop the oldest items
        first. Thread rows go last, so the chat list stays complete."""
        over = len(self.backlog) - MAX_BACKLOG
        if over <= 0:
            return
        for kind in ("i", "t"):
            for k in [k for k in self.backlog if k[0] == kind][:over]:
                del self.backlog[k]
                over -= 1
            if over <= 0:
                break
        log.warning("hub unreachable: dropped the oldest unpublished rows")

    def _prune(self, live_threads):
        """Forget digests of threads no source reports any more (bounded memory)."""
        if len(self.sent) <= MAX_SENT:
            return
        self.sent = {
            k: v for k, v in self.sent.items() if (k[1] if k[0] == "t" else k[1][0]) in live_threads
        }

    def tick(self, now=None):
        now = time.time() if now is None else now
        threads, items, kinds = [], [], []
        for name, source in (("t3", self.t3), ("claude-code", self.claude)):
            if source is None:
                continue
            kinds.append(name)
            try:
                t, i = source.poll(now)
            except Exception as exc:  # one source down never stops the other
                log.warning("%s: %s", name, exc)
                continue
            threads += t
            items += i
        self._queue("t", threads, lambda r: r["id"])
        self._queue("i", items, lambda r: (r["thread"], r["id"]))
        with self._fetched_lock:
            fetched, self._fetched = self._fetched, []
        if fetched:
            self._queue("i", fetched, lambda r: (r["thread"], r["id"]), force=True)
        if not self.backlog and now - self.last_publish < HEARTBEAT_S:
            return 0
        try:
            return self._publish_backlog(kinds, threads, now)
        finally:
            # After publishing, not before: a first sync queues more rows than the bound.
            self._trim_backlog()

    def _publish_backlog(self, kinds, threads, now) -> int:
        pending = list(self.backlog.items())
        fresh_threads = [(k, d, r) for k, (d, r) in pending if k[0] == "t"]
        fresh_items = [(k, d, r) for k, (d, r) in pending if k[0] == "i"]
        # Threads first, then items, in chunks the hub accepts.
        batches = []
        chunk, size = [], 0
        for entry in fresh_threads:
            weight = len(json.dumps(entry[2], ensure_ascii=False).encode()) + 16
            if chunk and (size + weight > MAX_BATCH_BYTES or len(chunk) >= MAX_THREAD_ROWS):
                batches.append((chunk, []))
                chunk, size = [], 0
            chunk.append(entry)
            size += weight
        batches.append((chunk, []))  # also the heartbeat when nothing changed
        chunk, size = [], 0
        for entry in fresh_items:
            weight = len(json.dumps(entry[2], ensure_ascii=False).encode()) + 16
            if chunk and (size + weight > MAX_BATCH_BYTES or len(chunk) >= self.chunk_rows):
                batches.append(([], chunk))
                chunk, size = [], 0
            chunk.append(entry)
            size += weight
        if chunk:
            batches.append(([], chunk))
        sent, self._posts, self._starved, self._refused = 0, MAX_POSTS, False, False
        for bt, bi in batches:
            sent += self._post(kinds, bt, bi)
        # A refused batch the budget could not split far enough: smaller chunks next tick, so
        # the bad row ends up alone; grow back once ticks go through.
        if self._starved:
            self.chunk_rows = max(1, self.chunk_rows // 2)
        elif not self._refused:
            self.chunk_rows = min(500, self.chunk_rows * 2)
        self.last_publish = now
        self._prune({t["id"] for t in threads})
        return sent

    def _post(self, kinds, bt, bi) -> int:
        """Publish one batch. A batch the hub refuses as invalid is split in halves until the
        refused rows stand alone; only those are dropped. At most MAX_POSTS requests a tick:
        rows not reached stay in the backlog for the next tick. Other errors propagate."""
        if self._posts <= 0:
            return 0  # out of requests this tick; the rows stay in the backlog
        self._posts -= 1
        body = {
            "host": self.host,
            "label": self.label,
            "kinds": kinds,
            "version": VERSION,
            "t3_url": self.t3_url,
            "threads": [r for _, _, r in bt],
            "items": [r for _, _, r in bi],
        }
        try:
            answer = _request(
                self.hub + "/api/live/publish", method="POST", token=self.token, body=body
            )
        except HttpError as exc:
            if exc.status not in (400, 413):
                raise  # network trouble, 5xx, 429: keep the rows and retry next tick
            rows = bt + bi
            self._refused = True
            if len(rows) == 1:
                log.warning("hub refused a row for good: %s", exc)
                self.backlog.pop(rows[0][0], None)
                return 0
            if self._posts <= 0:
                self._starved = True  # could not split far enough this tick
                return 0
            half = len(rows) // 2
            return sum(
                self._post(
                    kinds, [r for r in part if r[0][0] == "t"], [r for r in part if r[0][0] == "i"]
                )
                for part in (rows[:half], rows[half:])
            )
        skipped = (answer.get("changed") or {}).get("skipped") or 0
        if skipped:
            log.warning("hub skipped %d items whose thread it does not know", skipped)
        for k, digest, _ in bt + bi:
            self.sent[k] = digest
            if self.backlog.get(k, (None,))[0] == digest:
                del self.backlog[k]
        return len(bt) + len(bi)

    def deliver_once(self, wait=25):
        url = f"{self.hub}/api/live/outbox?host={urllib.parse.quote(self.host)}&wait={wait}"
        messages = _request(url, token=self.token, timeout=wait + 15).get("messages") or []
        for msg in messages:
            mid = int(msg["id"])
            if mid not in self.delivered:
                self.delivered[mid] = None  # on disk before sending: at most once
                try:
                    self._save_delivered()
                except OSError as exc:  # cannot promise at-most-once: do not send now
                    del self.delivered[mid]
                    log.warning("not delivering %s: cannot record it (%s)", mid, exc)
                    continue
                ok, detail = True, ""
                try:
                    if self.t3 is None:
                        raise RuntimeError("no T3 server on this host")
                    if msg.get("kind", "send") == "fetch":
                        items = self.t3.fetch(msg["native_thread"])
                        with self._fetched_lock:
                            self._fetched.extend(items)
                        detail = f"{len(items)} items"
                    elif msg.get("kind", "send") == "send":
                        self.t3.send(msg["native_thread"], msg["text"])
                    else:
                        raise RuntimeError(f"unknown outbox kind {msg.get('kind')!r}")
                except Exception as exc:
                    ok, detail = False, str(exc)[:300]
                self.delivered[mid] = [ok, detail]
                self._save_delivered()
                log.info(
                    "delivered %s to %s: %s", mid, msg["native_thread"], "ok" if ok else detail
                )
            outcome = self.delivered[mid]
            if outcome is None:  # the bridge stopped mid-send: unknown, so never send again
                outcome = [False, "bridge restarted while sending; not sent again"]
            self._ack(mid, *outcome)
        return len(messages)

    def _ack(self, outbox_id, ok, detail):
        for attempt in range(3):
            try:
                _request(
                    self.hub + "/api/live/outbox/ack",
                    method="POST",
                    token=self.token,
                    body={"host": self.host, "id": outbox_id, "ok": ok, "detail": detail},
                )
                return
            except HttpError as exc:
                if exc.status == 404:
                    return  # already settled (expired or acknowledged)
            except OSError:
                pass
            self.stop.wait(1 + attempt * 2)
        log.warning("ack %s failed; it is re-offered later and not sent again", outbox_id)

    def run(self):
        threading.Thread(target=self._deliver_loop, daemon=True, name="live-outbox").start()
        backoff = POLL_S
        while not self.stop.is_set():
            try:
                self.tick()
                backoff = POLL_S
            except Exception as exc:
                log.warning("publish: %s", exc)
                backoff = min(backoff * 2, 30)
            self.stop.wait(backoff)

    def _deliver_loop(self):
        backoff = 1
        while not self.stop.is_set():
            try:
                self.deliver_once()
                backoff = 1
            except Exception as exc:
                log.warning("outbox: %s", exc)
                self.stop.wait(backoff)
                backoff = min(backoff * 2, 30)


def from_env(env=os.environ) -> Bridge:
    hub = env.get("COMMONPLACE_URL", "").strip()
    token = env.get("COMMONPLACE_LIVE_TOKEN", "").strip()
    host = env.get("COMMONPLACE_LIVE_HOST", "").strip()
    if not (hub and token and host):
        raise SystemExit("set COMMONPLACE_URL, COMMONPLACE_LIVE_TOKEN and COMMONPLACE_LIVE_HOST")
    t3_cli = env.get("COMMONPLACE_LIVE_T3", "auto").strip()
    home = env.get("COMMONPLACE_LIVE_T3_HOME") or ""
    if t3_cli == "auto":
        # Jeffrey's Mac runs its T3 server from ~/.t3-mac with the t3-mac wrapper.
        if shutil.which("t3-mac", path=env.get("PATH")):
            t3_cli, home = "t3-mac", home or "~/.t3-mac"
        elif shutil.which("t3", path=env.get("PATH")):
            t3_cli = "t3"
        else:
            t3_cli = "off"
    t3 = None
    if t3_cli and t3_cli != "off":
        t3 = T3Source(t3_cli, home or env.get("T3CODE_HOME") or "~/.t3")
    claude = ClaudeSource() if env.get("COMMONPLACE_LIVE_CLAUDE", "1") != "0" else None
    return Bridge(
        hub,
        token,
        host,
        env.get("COMMONPLACE_LIVE_LABEL", ""),
        t3,
        claude,
        t3_url=env.get("COMMONPLACE_LIVE_T3_URL", "").strip(),
    )


# ── service install (launchd / systemd user unit) ─────────────────────────
SERVICE_LABEL = "dev.commonplace.live"
_SERVICE_PATH = "{home}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"


def render_launchd(python, script, env_file, log_file, home) -> bytes:
    import plistlib

    return plistlib.dumps(
        {
            "Label": SERVICE_LABEL,
            "ProgramArguments": [str(python), "-I", str(script), "--env-file", str(env_file)],
            "EnvironmentVariables": {"PATH": _SERVICE_PATH.format(home=home)},
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 10,
            "ProcessType": "Background",
            "StandardOutPath": str(log_file),
            "StandardErrorPath": str(log_file),
        }
    )


def render_systemd(python, script, env_file, home) -> str:
    return (
        "[Unit]\nDescription=Commonplace live bridge\nAfter=network-online.target\n\n"
        "[Service]\n"
        f"Environment=PATH={_SERVICE_PATH.format(home=home)}\n"
        f'ExecStart="{python}" -I "{script}" --env-file "{env_file}"\n'
        "Restart=always\nRestartSec=5\nUMask=0077\n\n"
        "[Install]\nWantedBy=default.target\n"
    )


def _write_private(path: Path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data if isinstance(data, bytes) else data.encode())
    os.replace(tmp, path)


def install_service(
    script, env_file, *, kind="auto", home=None, python=None, run=subprocess.run, activate=True
):
    """Write and (re)start the user service that runs ``script`` with ``env_file``."""
    home = Path(home or Path.home())
    if kind == "auto":
        kind = {"darwin": "launchd", "linux": "systemd"}.get(sys.platform, "")
    if kind not in ("launchd", "systemd"):
        raise SystemExit("choose launchd or systemd")
    python = (
        python
        or shutil.which("python3", path="/usr/bin:/usr/local/bin:/opt/homebrew/bin")
        or sys.executable
    )
    script, env_file = Path(script).resolve(), Path(env_file).resolve()
    if kind == "launchd":
        unit = home / "Library" / "LaunchAgents" / f"{SERVICE_LABEL}.plist"
        _write_private(
            unit,
            render_launchd(python, script, env_file, script.with_name("bridge.log"), home),
            0o644,
        )
        if activate:
            domain = f"gui/{os.getuid()}"
            run(["launchctl", "bootout", f"{domain}/{SERVICE_LABEL}"], capture_output=True)
            run(["launchctl", "bootstrap", domain, str(unit)], check=True)
    else:
        unit = home / ".config" / "systemd" / "user" / "commonplace-live.service"
        _write_private(unit, render_systemd(python, script, env_file, home), 0o644)
        if activate:
            run(["systemctl", "--user", "daemon-reload"], check=True)
            run(["systemctl", "--user", "enable", "commonplace-live.service"], check=True)
            run(["systemctl", "--user", "restart", "commonplace-live.service"], check=True)
    return {"kind": kind, "unit": str(unit), "script": str(script), "env_file": str(env_file)}


def read_env_file(path) -> dict:
    """``NAME='value'`` lines (shell-compatible, single-quoted or bare) from a private file."""
    env = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        env[name.strip()] = value
    return env


def main(argv=None):
    argv = list(argv or [])
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    env = dict(os.environ)
    if "--env-file" in argv:
        env.update(read_env_file(argv[argv.index("--env-file") + 1]))
    if "--install" in argv:
        if "--env-file" not in argv or argv.index("--env-file") + 1 >= len(argv):
            raise SystemExit("usage: bridge.py --install --env-file PATH")
        env_file = argv[argv.index("--env-file") + 1]
        print(json.dumps(install_service(Path(__file__), env_file)))
        return
    bridge = from_env(env)
    if "--once" in argv:
        print(json.dumps({"published": bridge.tick()}))
        return
    log.info("live bridge %s -> %s as %s", VERSION, bridge.hub, bridge.host)
    bridge.run()


if __name__ == "__main__":
    main(sys.argv[1:])
