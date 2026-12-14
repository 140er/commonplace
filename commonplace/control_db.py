"""The control database: users, workspaces, memberships, connections, audit log.

One SQLite file next to the workspaces. It never holds memory text: palaces
live in their own directories, one per workspace, and the audit log records
ids and decisions only.

Roles are ``owner`` and ``member``. Owners manage connections (tokens) for
everyone in the workspace; members can't. A connection belongs to one member
of one workspace and carries one policy. OAuth connections (a later PR) reuse
the same row with ``auth = 'oauth'`` and no token hash.

Boards (docs/boards) name actors ``conn:<connection name>`` and
``user:<user id>`` and store the same stamp, so connection names are unique
per workspace and limited to characters an actor ref can carry.

The audit log is append-only and ordered by ``seq``. A later webhook outbox
(wake webhooks) reads it as a feed: a delivery worker keeps its own cursor per
subscription, filters by workspace and connection scope, and sends ids only,
so the log needs no change and nothing is sent from inside a request.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import threading
import unicodedata
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

from . import bots_grant, decide_grant, tokens, trust_levels
from .admission import GATE
from .db_busy import BUSY_TIMEOUT_S, begin_immediate
from .decide_grant import DECIDE_SCOPE
from .policy import FEED_SCOPES, PIPELINE_SCOPE, Policy

SCHEMA_VERSION = 1
ROLES = ("owner", "member")
AUTH_KINDS = ("pat", "oauth")
DEFAULT_TOKEN_DAYS = 365
_LAST_USED_RESOLUTION_S = 60
_CONNECTION_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,119}")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL DEFAULT '',
    is_admin INTEGER NOT NULL DEFAULT 0,
    is_person INTEGER NOT NULL DEFAULT 1 CHECK (is_person IN (0,1)),
    is_disposable INTEGER NOT NULL DEFAULT 0 CHECK (is_disposable IN (0,1)),
    created_at TEXT NOT NULL,
    disabled_at TEXT
);
CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    slug TEXT,
    personal_of TEXT REFERENCES users(id),
    initial_space_pending INTEGER NOT NULL DEFAULT 0 CHECK (initial_space_pending IN (0,1)),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memberships (
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    role TEXT NOT NULL CHECK (role IN ('owner', 'member')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (workspace_id, user_id)
);
CREATE TABLE IF NOT EXISTS connections (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    client TEXT NOT NULL,
    auth TEXT NOT NULL CHECK (auth IN ('pat', 'oauth')),
    token_hash TEXT UNIQUE,
    token_hint TEXT NOT NULL DEFAULT '',
    policy TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT,
    revoked_at TEXT,
    last_used_at TEXT,
    parent_id TEXT REFERENCES connections(id),
    started_by TEXT NOT NULL DEFAULT 'user' CHECK (started_by IN ('user','agent')),
    UNIQUE (workspace_id, name),
    FOREIGN KEY (workspace_id, user_id) REFERENCES memberships(workspace_id, user_id)
);
CREATE TABLE IF NOT EXISTS runner_connections (
    connection_id TEXT PRIMARY KEY REFERENCES connections(id),
    machine_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('machine','worker'))
);
CREATE TABLE IF NOT EXISTS account_plans (
    user_id TEXT PRIMARY KEY REFERENCES users(id),
    plan TEXT NOT NULL CHECK (plan IN ('free','paid')),
    set_by TEXT NOT NULL,
    set_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS transcription_usage (
    user_id TEXT NOT NULL,
    day TEXT NOT NULL,
    seconds INTEGER NOT NULL,
    PRIMARY KEY(user_id, day)
);
CREATE TABLE IF NOT EXISTS rule_checks (
    workspace_id TEXT NOT NULL,
    agent TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('off','warn','enforce')),
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    PRIMARY KEY (workspace_id, agent)
);
CREATE TABLE IF NOT EXISTS rule_stores (
    workspace_id TEXT PRIMARY KEY,
    rules_store_id INTEGER,
    boards_store_id INTEGER
);
CREATE TABLE IF NOT EXISTS audit_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    workspace_id TEXT,
    user_id TEXT,
    connection_id TEXT,
    auth TEXT,
    action TEXT NOT NULL,
    tool TEXT,
    decision TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    wing TEXT,
    target_ids TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_audit_workspace ON audit_log(workspace_id, seq);
CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""


_FEED_NAMES = {PIPELINE_SCOPE: "pipeline", "pr_review:write": "review-comment"}


class ControlError(ValueError):
    """A refused control operation: unknown user, wrong role, duplicate name."""


class RunnerLinkedError(ControlError):
    """A runner connection must be managed with its machine registry."""

    def __init__(self):
        super().__init__("manage this runner under /api/runners")


def link_runner(conn, connection_id, machine_id, kind):
    """Link a runner connection inside the caller's control transaction."""
    conn.execute(
        "INSERT INTO runner_connections(connection_id, machine_id, kind) VALUES (?,?,?)",
        (connection_id, machine_id, kind),
    )


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


@dataclass(frozen=True)
class Principal:
    """Who a request is, as the gateway resolved it. Never from the client."""

    user_id: str
    user_email: str
    workspace_id: str
    connection_id: str
    connection: str
    client: str
    auth: str
    role: str
    policy: Policy
    person: bool = False  # a signed-in person (web session), not an agent's token
    parent_connection_id: Optional[str] = None
    parent_agent: Optional[str] = None
    runner: Optional[str] = None

    @property
    def actor(self) -> str:
        """The board actor ref for this caller (docs/boards/schema.sql)."""
        if self.person:
            return f"user:{self.user_id}"
        return f"conn:{self.connection}"

    def identity(self) -> dict:
        """The verified identity the worker stamps on writes."""
        return {
            **({"person": True} if self.person else {}),
            "user": self.user_id,
            "connection": self.connection,
            "client": self.client,
            "auth": self.auth,
            "trust": self.policy.trust,
            "workspace": self.workspace_id,
            "parent_agent": self.parent_agent,
        }


_DECIDE_MATCH = (
    "workspace_id = NEW.workspace_id AND user_id = NEW.user_id "
    "AND CASE WHEN json_valid(policy) THEN EXISTS ("
    "SELECT 1 FROM json_each(policy, '$.scopes') WHERE value = 'cards:decide') ELSE 0 END"
)
# Strips cards:decide from a demoted owner's connections, with one audit row each.
_DECIDE_DEMOTE_TRIGGER = f"""
    CREATE TRIGGER IF NOT EXISTS connections_decide_demote
    AFTER UPDATE OF role ON memberships
    WHEN OLD.role = 'owner' AND NEW.role != 'owner' BEGIN
        INSERT INTO audit_log(at, workspace_id, user_id, connection_id, auth, action,
                              decision, reason, target_ids)
        SELECT strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), workspace_id, user_id, id, auth,
               'connection.decide.revoke', 'ok', 'ownership lost', '[]'
        FROM connections WHERE {_DECIDE_MATCH};
        UPDATE connections SET policy = json_set(policy, '$.scopes', (
            SELECT json_group_array(value) FROM json_each(connections.policy, '$.scopes')
            WHERE value != 'cards:decide'))
        WHERE {_DECIDE_MATCH};
    END;
"""


class ControlDB:
    def __init__(self, path: str, *, compute_config=None):
        self.path = path
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self._close_lock = threading.Lock()
        self._closed = False
        self._pre_close: list[Callable[[], None]] = []
        self._conn = sqlite3.connect(
            path, timeout=BUSY_TIMEOUT_S, check_same_thread=False, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        with self._lock:
            self._conn.executescript(_SCHEMA)
            with self._tx() as conn:
                user_columns = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
                if "is_person" not in user_columns:
                    conn.execute(
                        "ALTER TABLE users ADD COLUMN is_person INTEGER NOT NULL DEFAULT 1 "
                        "CHECK (is_person IN (0,1))"
                    )
                if "is_disposable" not in user_columns:
                    conn.execute(
                        "ALTER TABLE users ADD COLUMN is_disposable INTEGER NOT NULL DEFAULT 0 "
                        "CHECK (is_disposable IN (0,1))"
                    )
                workspace_columns = {r[1] for r in conn.execute("PRAGMA table_info(workspaces)")}
                if "slug" not in workspace_columns:
                    conn.execute("ALTER TABLE workspaces ADD COLUMN slug TEXT")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS workspace_slug ON workspaces(slug)")
                if "initial_space_pending" not in workspace_columns:
                    conn.execute(
                        "ALTER TABLE workspaces ADD COLUMN initial_space_pending INTEGER "
                        "NOT NULL DEFAULT 0 CHECK (initial_space_pending IN (0,1))"
                    )
                columns = {r[1] for r in conn.execute("PRAGMA table_info(connections)")}
                if "display_name" not in columns:
                    conn.execute(
                        "ALTER TABLE connections ADD COLUMN display_name TEXT NOT NULL DEFAULT ''"
                    )
                if "parent_id" not in columns:
                    conn.execute(
                        "ALTER TABLE connections ADD COLUMN parent_id TEXT REFERENCES connections(id)"
                    )
                if "started_by" not in columns:
                    conn.execute(
                        "ALTER TABLE connections ADD COLUMN started_by TEXT NOT NULL DEFAULT 'user' "
                        "CHECK (started_by IN ('user','agent'))"
                    )
            for operation in ("INSERT", "UPDATE OF parent_id, workspace_id, started_by, auth"):
                suffix = "insert" if operation == "INSERT" else "update"
                self._conn.executescript(f"""
                    CREATE TRIGGER IF NOT EXISTS connections_parent_{suffix}
                    BEFORE {operation} ON connections BEGIN
                        SELECT RAISE(ABORT, 'parent must be an active connection in the same workspace')
                        WHERE NEW.parent_id IS NOT NULL AND (
                            NEW.started_by != 'agent' OR NEW.auth = 'oauth' OR NOT EXISTS (
                                SELECT 1 FROM connections WHERE id = NEW.parent_id
                                AND workspace_id = NEW.workspace_id AND revoked_at IS NULL
                            )
                        );
                        WITH RECURSIVE ancestors(id) AS (
                            SELECT NEW.parent_id UNION
                            SELECT c.parent_id FROM connections c JOIN ancestors a ON c.id = a.id
                            WHERE c.parent_id IS NOT NULL
                        )
                        SELECT RAISE(ABORT, 'connection parent cycle') FROM ancestors WHERE id = NEW.id;
                    END;
                """)
            # Losing ownership clears a stored cards:decide grant, so regaining
            # ownership never revives it without fresh consent. (Connections keep
            # their membership row unless the admin cleanup removes credentials.)
            self._conn.executescript(_DECIDE_DEMOTE_TRIGGER)
            self._conn.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        # Explicit service startup configuration only. Ordinary constructors,
        # requests and imports neither provision keys nor enable execution.
        if compute_config is not None:
            from .compute import _configure_control

            _configure_control(self, compute_config)

    def add_pre_close_callback(self, callback: Callable[[], None]) -> None:
        """Register an owned resource to stop before SQLite closes."""
        with self._close_lock:
            if self._closed:
                raise RuntimeError("Control database is closed")
            self._pre_close.append(callback)

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            error = None
            for callback in self._pre_close:
                try:
                    # A callback may join a worker that needs the SQL lock.
                    callback()
                except Exception as exc:
                    error = error or exc
            with self._lock:
                self._conn.close()
                self._closed = True
            coordinator = getattr(self, "_compute_coordinator", None)
            if coordinator is not None and getattr(self, "_compute_shutdown_complete", True):
                coordinator.close()
            self._pre_close.clear()
            if error is not None:
                raise error

    def _tx(self):
        conn = self._conn
        lock = self._lock

        class _Tx:
            def __enter__(self_inner):
                lock.__enter__()
                try:
                    begin_immediate(conn)
                except BaseException:
                    lock.__exit__(None, None, None)
                    raise
                return conn

            def __exit__(self_inner, exc_type, exc, tb):
                try:
                    conn.execute("ROLLBACK" if exc_type else "COMMIT")
                finally:
                    lock.__exit__(exc_type, exc, tb)
                return False

        return _Tx()

    # ── users ──
    def create_user(
        self,
        email: str,
        name: str = "",
        *,
        is_admin: bool = False,
        is_person: bool = True,
        is_disposable: bool = False,
    ) -> str:
        email = email.strip()
        if "@" not in email or len(email) > 254:
            raise ControlError(f"not an email address: {email!r}")
        uid = _new_id("usr")
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO users(id, email, name, is_admin, is_person, is_disposable, created_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (
                        uid,
                        email,
                        name.strip(),
                        int(is_admin),
                        int(is_person),
                        int(is_disposable),
                        _iso(_now()),
                    ),
                )
            except sqlite3.IntegrityError:
                raise ControlError(f"user {email} already exists") from None
        return uid

    def user(self, user_ref: str) -> sqlite3.Row:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM users WHERE id = ? OR email = ?", (user_ref, user_ref)
            ).fetchone()
        if row is None:
            raise ControlError(f"no such user: {user_ref}")
        return row

    def users(self) -> list:
        with self._lock:
            return self._conn.execute("SELECT * FROM users ORDER BY created_at").fetchall()

    def has_users(self) -> bool:
        with self._lock:
            return self._conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None

    def _cleanup_admin(self, actor: str):
        user = self.user(actor)
        if user["is_admin"] != 1 or user["disabled_at"]:
            raise ControlError("active instance admin access required")
        return user["id"]

    @staticmethod
    def _credential_cleanup(conn, user_id, workspace_id=None):
        """An explicit credential allowlist; never walk or delete workspace content."""
        present = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        scope = "user_id = :uid"
        params = {"uid": user_id}
        if workspace_id is not None:
            scope += " AND workspace_id = :wid"
            params["wid"] = workspace_id
        connection_scope = f"connection_id IN (SELECT id FROM connections WHERE {scope})"
        plan = []
        if "oauth_client_approvals" in present:
            approval_scope = "approved_by = :uid"
            if workspace_id is not None:
                approval_scope += " AND workspace_id = :wid"
            plan.append(("oauth_client_approvals", approval_scope, params))
        for table in ("oauth_codes", "oauth_tokens", "runner_connections"):
            if table in present:
                plan.append((table, connection_scope, params))
        for table in ("oauth_person_grants", "account_delete_checks", "account_delete_tokens"):
            if table in present:
                # Include stale person credentials even when their connection is gone.
                plan.append((table, f"({connection_scope}) OR ({scope})", params))
        for table in ("sessions", "login_links", "oauth_requests"):
            if table in present:
                plan.append((table, scope, params))
        plan.append(("connections", scope, params))
        return plan

    @staticmethod
    def _cleanup_counts(conn, plan):
        return {
            table: conn.execute(f"SELECT count(*) FROM {table} WHERE {where}", params).fetchone()[0]
            for table, where, params in plan
        }

    @staticmethod
    def _execute_cleanup(conn, plan):
        if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise ControlError("cleanup requires foreign-key checks")
        # Literal control-table statements keep the write boundary explicit.
        # A plan can narrow these predicates, never choose a content table.
        statements = {
            "oauth_client_approvals": "DELETE FROM oauth_client_approvals WHERE ",
            "oauth_codes": "DELETE FROM oauth_codes WHERE ",
            "oauth_tokens": "DELETE FROM oauth_tokens WHERE ",
            "runner_connections": "DELETE FROM runner_connections WHERE ",
            "oauth_person_grants": "DELETE FROM oauth_person_grants WHERE ",
            "account_delete_checks": "DELETE FROM account_delete_checks WHERE ",
            "account_delete_tokens": "DELETE FROM account_delete_tokens WHERE ",
            "sessions": "DELETE FROM sessions WHERE ",
            "login_links": "DELETE FROM login_links WHERE ",
            "oauth_requests": "DELETE FROM oauth_requests WHERE ",
            "connections": "DELETE FROM connections WHERE ",
            "memberships": "DELETE FROM memberships WHERE ",
            "account_plans": "DELETE FROM account_plans WHERE ",
            "transcription_usage": "DELETE FROM transcription_usage WHERE ",
            "user_identities": "DELETE FROM user_identities WHERE ",
            "ingest_cadence": "DELETE FROM ingest_cadence WHERE ",
            "email_challenges": "DELETE FROM email_challenges WHERE ",
            "users": "DELETE FROM users WHERE ",
        }
        if any(table not in statements for table, _, _ in plan):
            raise ControlError("unsupported cleanup table")
        for table, where, params in plan:
            conn.execute(statements[table] + where, params)
        if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ControlError("related records remain; use the account-deletion flow")

    def remove_member(
        self,
        workspace_ref: str,
        user_ref: str,
        *,
        actor: str,
        reason: str = "",
        force_owner: bool = False,
        dry_run: bool = True,
    ) -> dict:
        """Remove access atomically while retaining the user's attributed workspace data."""
        try:
            with self._tx() as conn:
                actor_id = self._cleanup_admin(actor)
                wid = self.workspace(workspace_ref)["id"]
                user = conn.execute(
                    "SELECT * FROM users WHERE id=? OR email=?", (user_ref, user_ref)
                ).fetchone()
                if user is None or self.role(wid, user["id"]) is None:
                    return {"state": "already absent"}
                uid = user["id"]
                if self.role(wid, uid) == "owner":
                    other_owner = conn.execute(
                        "SELECT 1 FROM memberships m JOIN users u ON u.id=m.user_id "
                        "WHERE m.workspace_id=? AND m.user_id!=? AND m.role='owner' "
                        "AND u.disabled_at IS NULL",
                        (wid, uid),
                    ).fetchone()
                    if other_owner is None:
                        raise ControlError("cannot remove the last owner of a workspace")
                    if not force_owner:
                        raise ControlError(
                            "removing an owner requires --force-owner and a second owner"
                        )
                plan = self._credential_cleanup(conn, uid, wid)
                plan.append(
                    ("memberships", "workspace_id=:wid AND user_id=:uid", {"wid": wid, "uid": uid})
                )
                counts = self._cleanup_counts(conn, plan)
                if not dry_run:
                    self._execute_cleanup(conn, plan)
                    self.audit(
                        action="member.remove",
                        decision="ok",
                        workspace_id=wid,
                        user_id=actor_id,
                        auth="cli",
                        reason=reason,
                        target_ids=[uid],
                    )
                return {"state": "dry-run" if dry_run else "removed", "delete": counts}
        except sqlite3.IntegrityError:
            raise ControlError(
                "related records prevent member removal; use the account-deletion flow"
            ) from None

    def delete_user(
        self,
        user_ref: str,
        *,
        actor: str,
        reason: str = "",
        dry_run: bool = True,
    ) -> dict:
        """Delete only unjoined disposable accounts, in one foreign-key-checked transaction."""
        try:
            with self._tx() as conn:
                actor_id = self._cleanup_admin(actor)
                user = conn.execute(
                    "SELECT * FROM users WHERE id=? OR email=?", (user_ref, user_ref)
                ).fetchone()
                if user is None:
                    return {"state": "already absent"}
                uid = user["id"]
                domain = user["email"].rsplit("@", 1)[-1].casefold()
                if not user["is_disposable"] and domain not in {"example.invalid", "example.test"}:
                    raise ControlError("account is not disposable; use the account-deletion flow")
                if conn.execute(
                    "SELECT 1 FROM workspaces w WHERE "
                    "(w.personal_of=:uid OR EXISTS (SELECT 1 FROM memberships m "
                    "WHERE m.workspace_id=w.id AND m.user_id=:uid AND m.role='owner')) "
                    "AND EXISTS (SELECT 1 FROM memberships m WHERE m.workspace_id=w.id "
                    "AND m.user_id!=:uid)",
                    {"uid": uid},
                ).fetchone():
                    raise ControlError(
                        "account owns a workspace with other members; use the account-deletion flow"
                    )
                if conn.execute("SELECT 1 FROM memberships WHERE user_id=?", (uid,)).fetchone():
                    raise ControlError(
                        "account has remaining memberships; use member remove or the account-deletion flow"
                    )
                if (
                    user["is_admin"]
                    and conn.execute(
                        "SELECT 1 FROM users WHERE id!=? AND is_admin=1 AND disabled_at IS NULL",
                        (uid,),
                    ).fetchone()
                    is None
                ):
                    raise ControlError(
                        "cannot delete the last instance admin; use the account-deletion flow"
                    )
                plan = self._credential_cleanup(conn, uid)
                present = {
                    r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                for table, column in (
                    ("account_plans", "user_id"),
                    ("transcription_usage", "user_id"),
                    ("user_identities", "user_id"),
                    ("ingest_cadence", "account_id"),
                    ("email_challenges", "email"),
                ):
                    if table in present:
                        # GitHub's permanent subject reservation is deliberately not removed.
                        plan.append(
                            (
                                table,
                                f"{column}=:value COLLATE NOCASE",
                                {"value": user["email"] if column == "email" else uid},
                            )
                        )
                plan.append(("users", "id=:uid", {"uid": uid}))
                counts = self._cleanup_counts(conn, plan)
                detached = conn.execute(
                    "SELECT count(*) FROM workspaces WHERE personal_of=?", (uid,)
                ).fetchone()[0]
                if not dry_run:
                    # An empty retained personal workspace keeps its data and loses only this pointer.
                    conn.execute(
                        "UPDATE workspaces SET personal_of=NULL WHERE personal_of=?", (uid,)
                    )
                    self._execute_cleanup(conn, plan)
                    self.audit(
                        action="user.delete",
                        decision="ok",
                        user_id=actor_id,
                        auth="cli",
                        reason=reason,
                        target_ids=[uid],
                    )
                return {
                    "state": "dry-run" if dry_run else "deleted",
                    "delete": counts,
                    "detach_personal_workspaces": detached,
                }
        except sqlite3.IntegrityError:
            raise ControlError(
                "related records prevent user deletion; use the account-deletion flow"
            ) from None

    # ── workspaces and memberships ──
    def create_workspace(
        self,
        name: str,
        owner_ref: str,
        *,
        personal: bool = False,
        initial_space_pending: bool = False,
        audit_reason: str = "",
        conn=None,
    ) -> str:
        owner = self.user(owner_ref)
        name = name.strip()
        if not name:
            raise ControlError("workspace name is empty")
        wid = _new_id("ws")
        stem = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
        stem = re.sub(r"[^a-z0-9]+", "-", stem).strip("-")[:64].rstrip("-") or "workspace"
        slug = f"{stem}-{wid[3:]}"
        now = _iso(_now())
        # A new workspace adds stores to the data tree: never during a backup cut.
        with GATE.creating(), self._lock, self._tx() if conn is None else nullcontext(conn) as conn:
            conn.execute(
                "INSERT INTO workspaces(id, name, slug, personal_of, initial_space_pending, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (
                    wid,
                    name,
                    slug,
                    owner["id"] if personal else None,
                    int(initial_space_pending),
                    now,
                ),
            )
            conn.execute(
                "INSERT INTO memberships(workspace_id, user_id, role, created_at) VALUES (?,?,?,?)",
                (wid, owner["id"], "owner", now),
            )
        self.audit(
            action="workspace.create",
            decision="ok",
            workspace_id=wid,
            user_id=owner["id"],
            reason=audit_reason,
        )
        return wid

    def workspace(self, ref: str) -> sqlite3.Row:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM workspaces WHERE id = ? OR name = ?", (ref, ref)
            ).fetchall()
        if len(row) != 1:
            raise ControlError(
                f"no such workspace: {ref}" if not row else f"workspace name {ref!r} is ambiguous"
            )
        return row[0]

    def workspaces(self) -> list:
        with self._lock:
            return self._conn.execute("SELECT * FROM workspaces ORDER BY created_at").fetchall()

    def role(self, workspace_id: str, user_id: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT role FROM memberships WHERE workspace_id = ? AND user_id = ?",
                (workspace_id, user_id),
            ).fetchone()
        return row["role"] if row else None

    def require_owner(self, workspace_id: str, actor_id: str) -> None:
        if self.role(workspace_id, actor_id) != "owner":
            raise ControlError("only a workspace owner can do that")

    def add_member(self, workspace_ref: str, user_ref: str, role: str, *, actor: str) -> None:
        if role not in ROLES:
            raise ControlError(f"role must be one of {', '.join(ROLES)}")
        ws = self.workspace(workspace_ref)
        user = self.user(user_ref)
        actor_id = self.user(actor)["id"]
        self.require_owner(ws["id"], actor_id)
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO memberships(workspace_id, user_id, role, created_at) "
                    "VALUES (?,?,?,?)",
                    (ws["id"], user["id"], role, _iso(_now())),
                )
            except sqlite3.IntegrityError:
                raise ControlError(f"{user['email']} is already in {ws['name']}") from None
        self.audit(
            action="member.add",
            decision="ok",
            workspace_id=ws["id"],
            user_id=actor_id,
            reason=f"{user['id']}:{role}",
        )

    def members(self, workspace_ref: str) -> list:
        ws = self.workspace(workspace_ref)
        with self._lock:
            return self._conn.execute(
                "SELECT u.id, u.email, m.role FROM memberships m JOIN users u ON u.id = m.user_id "
                "WHERE m.workspace_id = ? ORDER BY m.created_at",
                (ws["id"],),
            ).fetchall()

    # ── connections (personal access tokens) ──
    def create_token(
        self,
        *,
        workspace_ref: str,
        user_ref: str,
        name: str,
        client: str,
        policy: Policy,
        actor: str,
        expires_days: Optional[int] = DEFAULT_TOKEN_DAYS,
        parent: Optional[str] = None,
        grantor: Optional["Principal"] = None,
        display_name: str = "",
    ) -> tuple:
        """Create a connection with a new token. Returns ``(connection_id, token)``.

        ``grantor`` is the signed-in owner's principal; only it can add cards:decide.

        The token is returned once and only its hash is stored.
        """
        ws = self.workspace(workspace_ref)
        user = self.user(user_ref)
        actor_id = self.user(actor)["id"]
        self.require_owner(ws["id"], actor_id)
        role = self.role(ws["id"], user["id"])
        if role is None:
            raise ControlError(f"{user['email']} is not a member of {ws['name']}")
        if "admin" in policy.scopes and role != "owner":
            raise ControlError("only an owner's connection can hold the admin scope")
        if "private:read" in policy.scopes and role != "owner":
            raise ControlError("only an owner's connection can hold the private:read scope")
        for feed in FEED_SCOPES:
            if feed in policy.scopes and (
                policy.scopes != (feed,) or role != "owner" or parent is not None
            ):
                raise ControlError(
                    f"a {_FEED_NAMES[feed]} token holds only the {feed} scope, belongs to a "
                    "workspace owner and has no parent"
                )
        if DECIDE_SCOPE in policy.scopes:
            # Only the signed-in owner's browser grants it, for their own top-level app.
            try:
                decide_grant.require_grantor(self, grantor, ws["id"], user["id"])
            except decide_grant.GrantRefused:
                raise ControlError(
                    "only the signed-in owner can give their own top-level connection "
                    "the cards:decide scope"
                ) from None
            if (
                actor_id != user["id"]
                or parent is not None
                or client.strip() == decide_grant.SEAT_CLIENT
            ):
                raise ControlError(decide_grant.TOP_LEVEL_TEXT)
        if set(bots_grant.SCOPES) & set(policy.scopes):
            # A signed-in member's grant for their own top-level app; never agent machinery.
            try:
                bots_grant.require_grantor(self, grantor, ws["id"], user["id"])
            except bots_grant.GrantRefused:
                raise ControlError(
                    "only the signed-in member can give their own top-level connection "
                    "the bots scopes"
                ) from None
            if (
                actor_id != user["id"]
                or parent is not None
                or client.strip() == decide_grant.SEAT_CLIENT
                or bots_grant.CHAT_SCOPE not in policy.scopes
            ):
                raise ControlError(bots_grant.TOP_LEVEL_TEXT)
        name = name.strip()
        if not isinstance(display_name, str) or len(display_name) > 120:
            raise ControlError("display name must be at most 120 characters")
        client = client.strip()
        if not _CONNECTION_NAME.fullmatch(name):
            raise ControlError(
                "connection name: up to 120 of letters, digits and . _ : @ - (e.g. grok:coordinator)"
            )
        if not client or len(client) > 60:
            raise ControlError("client must be 1-60 characters")
        token = tokens.new_token()
        cid = _new_id("conn")
        now = _now()
        expires = _iso(now + timedelta(days=expires_days)) if expires_days else None
        with self._lock:
            for feed in FEED_SCOPES:
                if (
                    feed in policy.scopes
                    and self._conn.execute(
                        "SELECT 1 FROM connections WHERE workspace_id=? AND revoked_at IS NULL "
                        "AND (expires_at IS NULL OR expires_at > ?) AND policy LIKE ?",
                        (ws["id"], _iso(now), f'%"{feed}"%'),
                    ).fetchone()
                ):
                    raise ControlError(
                        f"this workspace already has a {_FEED_NAMES[feed]} token; "
                        "revoke it before making another"
                    )
            if parent is not None and (not isinstance(parent, str) or not parent.strip()):
                raise ControlError("parent must be a connection name or id")
            if parent == name:
                raise ControlError("a connection cannot be its own parent")
            parent_row = self.connection(parent, ws["id"]) if parent is not None else None
            if parent_row is not None and parent_row["revoked_at"]:
                raise ControlError("parent connection is revoked")
            if (
                parent_row is not None
                and self._conn.execute(
                    "SELECT 1 FROM runner_connections WHERE connection_id=?", (parent_row["id"],)
                ).fetchone()
            ):
                raise ControlError("a runner connection cannot be a parent")
            try:
                self._conn.execute(
                    "INSERT INTO connections(id, workspace_id, user_id, name, display_name, client, auth, "
                    "token_hash, token_hint, policy, created_by, created_at, expires_at, parent_id, started_by) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        cid,
                        ws["id"],
                        user["id"],
                        name,
                        display_name.strip(),
                        client,
                        "pat",
                        tokens.token_hash(token),
                        tokens.token_hint(token),
                        policy.to_json(),
                        actor_id,
                        _iso(now),
                        expires,
                        parent_row["id"] if parent_row is not None else None,
                        "agent" if parent_row is not None else "user",
                    ),
                )
            except sqlite3.IntegrityError as exc:
                if "UNIQUE constraint failed: connections" in str(exc):
                    raise ControlError(f"a connection named {name!r} already exists") from None
                raise ControlError(str(exc)) from None
        self.audit(
            action="token.create",
            decision="ok",
            workspace_id=ws["id"],
            user_id=actor_id,
            connection_id=cid,
            auth="pat",
        )
        return cid, token

    def top_level_connection(self, connection_id: str, workspace_ref: str) -> sqlite3.Row:
        """Follow stored connection ids, refusing invalid or cyclic ancestry."""
        with self._lock:
            workspace_id = self.workspace(workspace_ref)["id"]
            seen = set()
            while True:
                if connection_id in seen:
                    raise ControlError("connection parent cycle")
                seen.add(connection_id)
                row = self._conn.execute(
                    "SELECT * FROM connections WHERE id=? AND workspace_id=?",
                    (connection_id, workspace_id),
                ).fetchone()
                if row is None:
                    raise ControlError("parent connection not found in this workspace")
                if row["parent_id"] is None:
                    return row
                connection_id = row["parent_id"]

    def connection(self, ref: str, workspace_ref: Optional[str] = None) -> sqlite3.Row:
        sql = "SELECT * FROM connections WHERE (id = ? OR name = ?)"
        params: list = [ref, ref]
        if workspace_ref:
            sql += " AND workspace_id = ?"
            params.append(self.workspace(workspace_ref)["id"])
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        if len(rows) != 1:
            raise ControlError(
                f"no such connection: {ref}"
                if not rows
                else f"{ref!r} is ambiguous: add --workspace"
            )
        return rows[0]

    def connections(self, workspace_ref: Optional[str] = None) -> list:
        sql = "SELECT * FROM connections"
        params: list = []
        if workspace_ref:
            sql += " WHERE workspace_id = ?"
            params.append(self.workspace(workspace_ref)["id"])
        with self._lock:
            return self._conn.execute(sql + " ORDER BY created_at", params).fetchall()

    def revoke(
        self,
        ref: str,
        *,
        actor: str,
        workspace_ref: Optional[str] = None,
        _runner_owned: bool = False,
    ) -> None:
        row = self.connection(ref, workspace_ref)
        actor_id = self.user(actor)["id"]
        if actor_id != row["user_id"]:
            self.require_owner(row["workspace_id"], actor_id)
        with self._lock:
            if (
                not _runner_owned
                and self._conn.execute(
                    "SELECT 1 FROM runner_connections WHERE connection_id=?", (row["id"],)
                ).fetchone()
            ):
                raise RunnerLinkedError()
            self._conn.execute(
                "UPDATE connections SET revoked_at = COALESCE(revoked_at, ?) WHERE id = ?",
                (_iso(_now()), row["id"]),
            )
        self.audit(
            action="token.revoke",
            decision="ok",
            workspace_id=row["workspace_id"],
            user_id=actor_id,
            connection_id=row["id"],
            auth=row["auth"],
        )

    def rotate_token(
        self,
        ref: str,
        *,
        actor: str,
        workspace_ref: str,
        expires_days: int = DEFAULT_TOKEN_DAYS,
        _runner_owned: bool = False,
    ) -> str:
        """Replace a live PAT's secret, preserving its identity and permissions."""
        with self._lock:
            row = self.connection(ref, workspace_ref)
            actor_id = self.user(actor)["id"]
            self.require_owner(row["workspace_id"], actor_id)
            if (
                not _runner_owned
                and self._conn.execute(
                    "SELECT 1 FROM runner_connections WHERE connection_id=?", (row["id"],)
                ).fetchone()
            ):
                raise RunnerLinkedError()
            if row["auth"] != "pat" or row["revoked_at"]:
                raise ControlError("only active personal access tokens can be rotated")
            expires = _parse(row["expires_at"])
            if expires is not None and expires <= _now():
                # Expiry ended the app's eligibility: reviving it needs fresh consent.
                self.clear_decide(row["id"], reason="expired", user_id=actor_id)
            token = tokens.new_token()
            self._conn.execute(
                "UPDATE connections SET token_hash=?, token_hint=?, expires_at=?, "
                "last_used_at=NULL WHERE id=?",
                (
                    tokens.token_hash(token),
                    tokens.token_hint(token),
                    _iso(_now() + timedelta(days=expires_days)),
                    row["id"],
                ),
            )
            self.audit(
                action="token.rotate",
                decision="ok",
                workspace_id=row["workspace_id"],
                user_id=actor_id,
                connection_id=row["id"],
                auth="pat",
            )
        return token

    def set_connection_read_wings(self, ref, wings, *, actor, workspace_ref):
        """Change only a live agent's read policy, keeping its token and identity."""
        with self._lock, self._tx():
            row = self.connection(ref, workspace_ref)
            actor_id = self.user(actor)["id"]
            self.require_owner(row["workspace_id"], actor_id)
            principal = self.authenticate_connection(row["id"])
            if principal is not None and principal.runner is not None:
                raise RunnerLinkedError()
            if row["auth"] != "pat" or principal is None:
                raise ControlError("only active personal access tokens can be updated")
            policy = json.loads(row["policy"])
            policy["read_wings"] = list(wings)
            self._conn.execute(
                "UPDATE connections SET policy=? WHERE id=?",
                (json.dumps(policy, sort_keys=True), row["id"]),
            )
            self.audit(
                action="connection.read_wings",
                decision="ok",
                workspace_id=row["workspace_id"],
                user_id=actor_id,
                connection_id=row["id"],
                auth="pat",
            )

    def set_connection_trust(self, ref, trust, *, actor, workspace_ref):
        """Move one active personal access token between ``untrusted`` and ``standard``.

        ``actor`` is the signed-in owner's principal, never a bare user id or an agent. The new
        level goes through the policy's own construction checks, so nothing is allowed that the
        policy would refuse at creation. ``trusted`` is never granted here and a connection that
        holds it is left alone. Refusals carry a message safe to show the owner.
        """
        with self._lock, self._tx():
            row = self.connection(ref, workspace_ref)
            if (
                actor is None
                or not getattr(actor, "person", False)
                or actor.workspace_id != row["workspace_id"]
                or self.role(row["workspace_id"], actor.user_id) != "owner"
            ):
                raise ControlError(trust_levels.OWNER_ONLY_TEXT)
            if row["auth"] != "pat":
                raise ControlError(trust_levels.OAUTH_TEXT)
            if decide_grant.is_runner(self, row["id"]) or decide_grant.is_seat(
                self, row["id"], row["client"]
            ):
                raise ControlError(trust_levels.MACHINERY_TEXT)
            if self.authenticate_connection(row["id"]) is None:
                raise ControlError(trust_levels.INACTIVE_TEXT)
            policy = json.loads(row["policy"])
            before = policy.get("trust", "untrusted")
            if before not in trust_levels.SETTABLE:
                raise ControlError(trust_levels.TRUSTED_TEXT)
            refusal = trust_levels.target_refusal(row["policy"], trust)
            if refusal:
                raise ControlError(refusal)
            if before == trust:
                return
            policy["trust"] = trust
            self._conn.execute(
                "UPDATE connections SET policy=? WHERE id=?",
                (json.dumps(policy, sort_keys=True), row["id"]),
            )
            self.audit(
                action="connection.trust",
                decision="ok",
                workspace_id=row["workspace_id"],
                user_id=actor.user_id,
                connection_id=row["id"],
                auth=row["auth"],
                reason=f"{before} -> {trust}",
            )

    LIVE_SCOPES = ("agents:send", "threads:read")

    def set_connection_live_scopes(self, ref, *, add=(), remove=(), actor, workspace_ref):
        """Grant or withdraw the live-agent scopes on one active PAT (operator CLI).

        Only :data:`LIVE_SCOPES` move here; every other scope keeps its own consent path.
        ``actor`` is a user id or email who must own the connection's workspace. The result goes
        through the policy's own checks, so ``agents:send`` still works only for a trusted token.
        """
        wanted = set(add) | set(remove)
        if not wanted or not wanted <= set(self.LIVE_SCOPES) or set(add) & set(remove):
            raise ControlError(f"only {', '.join(self.LIVE_SCOPES)} can be changed here")
        with self._lock, self._tx():
            row = self.connection(ref, workspace_ref)
            user = self.user(actor)
            if self.role(row["workspace_id"], user["id"]) != "owner":
                raise ControlError("only a workspace owner can change these scopes")
            if row["auth"] != "pat" or decide_grant.is_runner(self, row["id"]):
                raise ControlError("only a personal access token can hold live scopes")
            if self.authenticate_connection(row["id"]) is None:
                raise ControlError("the connection is revoked or expired")
            policy = json.loads(row["policy"])
            before = set(policy.get("scopes", ()))
            after = (before | set(add)) - set(remove)
            if after == before:
                return sorted(after)
            policy["scopes"] = sorted(after)
            Policy.from_json(json.dumps(policy))  # the stored policy stays valid
            self._conn.execute(
                "UPDATE connections SET policy=? WHERE id=?",
                (json.dumps(policy, sort_keys=True), row["id"]),
            )
            self.audit(
                action="connection.live_scopes",
                decision="ok",
                workspace_id=row["workspace_id"],
                user_id=user["id"],
                connection_id=row["id"],
                auth=row["auth"],
                reason=" ".join(
                    [*(f"+{s}" for s in sorted(add)), *(f"-{s}" for s in sorted(remove))]
                ),
            )
            return sorted(after)

    def set_connection_decide(self, ref, allowed, *, actor, workspace_ref):
        """Grant or withdraw cards:decide on the signed-in owner's own top-level app.

        ``actor`` is the signed-in owner's principal, never a bare user id or an
        agent. Granting is for personal access tokens; OAuth clients gain it only
        through consent. Withdrawing works for both and takes effect on the next
        request. Refusals carry a message safe to show the owner.
        """
        with self._lock, self._tx():
            row = self.connection(ref, workspace_ref)
            try:
                decide_grant.require_grantor(self, actor, row["workspace_id"], row["user_id"])
            except decide_grant.GrantRefused as exc:
                raise ControlError(str(exc)) from None
            if decide_grant.is_runner(self, row["id"]):
                raise RunnerLinkedError()
            # Withdrawing always works, also on expired or revoked connections;
            # granting needs a live connection.
            if allowed and self.authenticate_connection(row["id"]) is None:
                raise ControlError(decide_grant.INACTIVE_TEXT)
            if allowed:
                reason = decide_grant.refusal(self, row) or (
                    decide_grant.OAUTH_GRANT_TEXT if row["auth"] != "pat" else None
                )
                if reason:
                    raise ControlError(reason)
            elif row["auth"] not in ("pat", "oauth"):
                raise ControlError(decide_grant.TOP_LEVEL_TEXT)
            policy = json.loads(row["policy"])
            scopes = set(policy.get("scopes", ())) - {DECIDE_SCOPE}
            policy["scopes"] = sorted(scopes | ({DECIDE_SCOPE} if allowed else set()))
            self._conn.execute(
                "UPDATE connections SET policy=? WHERE id=?",
                (json.dumps(policy, sort_keys=True), row["id"]),
            )
            self.audit(
                action="connection.decide.grant" if allowed else "connection.decide.revoke",
                decision="ok",
                workspace_id=row["workspace_id"],
                user_id=actor.user_id,
                connection_id=row["id"],
                auth=row["auth"],
            )

    def set_connection_bots(self, ref, *, chat, confirm, actor, workspace_ref, learned=None):
        """Set ``bots:chat``, ``bots:confirm`` and ``bots:learned`` on the person's own top-level app.

        ``actor`` is the signed-in person's principal (any role). Confirming and reading learned
        items need chat (asking for either alone is refused); withdrawing chat withdraws all.
        ``learned=None`` leaves the learned scope as it is. Granting is for personal access tokens; OAuth clients
        gain the scopes only through consent. Withdrawing works for both and takes effect on
        the next request. Refusals carry a message safe to show the person.
        """
        with self._lock, self._tx():
            row = self.connection(ref, workspace_ref)
            try:
                bots_grant.require_grantor(self, actor, row["workspace_id"], row["user_id"])
            except bots_grant.GrantRefused as exc:
                raise ControlError(str(exc)) from None
            if decide_grant.is_runner(self, row["id"]):
                raise RunnerLinkedError()
            chat, confirm = bool(chat), bool(confirm)
            policy = json.loads(row["policy"])
            before = set(policy.get("scopes", ()))
            if learned is None:
                learned = bots_grant.LEARNED_SCOPE in before and chat
            learned = bool(learned)
            if (confirm or learned) and not chat:
                raise ControlError(bots_grant.NEEDS_CHAT_TEXT)
            wanted = {
                s
                for s, on in (
                    (bots_grant.CHAT_SCOPE, chat),
                    (bots_grant.CONFIRM_SCOPE, confirm),
                    (bots_grant.LEARNED_SCOPE, learned),
                )
                if on
            }
            added = wanted - before
            if added:
                if self.authenticate_connection(row["id"]) is None:
                    raise ControlError(bots_grant.INACTIVE_TEXT)
                reason = bots_grant.refusal(self, row) or (
                    bots_grant.OAUTH_GRANT_TEXT if row["auth"] != "pat" else None
                )
                if reason:
                    raise ControlError(reason)
            elif row["auth"] not in ("pat", "oauth"):
                raise ControlError(bots_grant.TOP_LEVEL_TEXT)
            policy["scopes"] = sorted((before - set(bots_grant.SCOPES)) | wanted)
            self._conn.execute(
                "UPDATE connections SET policy=? WHERE id=?",
                (json.dumps(policy, sort_keys=True), row["id"]),
            )
            for scope in sorted(added):
                self._audit_bots(row, actor.user_id, bots_grant.AUDIT_GRANT, scope)
            for scope in sorted((before & set(bots_grant.SCOPES)) - wanted):
                self._audit_bots(row, actor.user_id, bots_grant.AUDIT_REVOKE, scope)

    def _audit_bots(self, row, user_id, action, scope, reason=""):
        self.audit(
            action=action,
            decision="ok",
            workspace_id=row["workspace_id"],
            user_id=user_id,
            connection_id=row["id"],
            auth=row["auth"],
            tool=scope,
            reason=reason,
        )

    def authenticate_token(self, token: str) -> Optional[Principal]:
        """The principal for a bearer token, or ``None``. Checked on every request."""
        if not tokens.looks_like_token(token):
            return None
        digest = tokens.token_hash(token)
        with self._lock:
            row = self._conn.execute(
                "SELECT c.*, u.email AS user_email, u.disabled_at AS user_disabled, m.role AS role, "
                "r.kind AS runner_kind "
                "FROM connections c JOIN users u ON u.id = c.user_id "
                "LEFT JOIN memberships m ON m.workspace_id = c.workspace_id "
                "AND m.user_id = c.user_id "
                "LEFT JOIN runner_connections r ON r.connection_id = c.id "
                "WHERE c.token_hash = ? AND c.auth = 'pat'",
                (digest,),
            ).fetchone()
        if row is None or not tokens.hashes_match(row["token_hash"], digest):
            return None
        return self._connection_principal(row, touch=True)

    def authenticate_connection(self, connection_id: str) -> Optional[Principal]:
        """Rebuild a durable subscription owner's current connection authority."""
        with self._lock:
            row = self._conn.execute(
                "SELECT c.*, u.email AS user_email, u.disabled_at AS user_disabled, m.role, "
                "r.kind AS runner_kind "
                "FROM connections c JOIN users u ON u.id = c.user_id "
                "LEFT JOIN memberships m ON m.workspace_id = c.workspace_id "
                "AND m.user_id = c.user_id "
                "LEFT JOIN runner_connections r ON r.connection_id = c.id WHERE c.id = ?",
                (connection_id,),
            ).fetchone()
            return self._connection_principal(row)

    def _connection_principal(self, row, *, touch=False) -> Optional[Principal]:
        if row is None:
            return None
        now = _now()
        if row["revoked_at"] or row["user_disabled"] or row["role"] is None:
            return None
        expires = _parse(row["expires_at"])
        if expires is not None and expires <= now:
            return None
        if touch:
            self._touch(row, now)
        return Principal(
            user_id=row["user_id"],
            user_email=row["user_email"],
            workspace_id=row["workspace_id"],
            connection_id=row["id"],
            connection=row["name"],
            client=row["client"],
            auth=row["auth"],
            role="member" if row["runner_kind"] is not None else row["role"],
            policy=Policy.from_json(row["policy"]).for_role(row["role"]),
            parent_connection_id=row["parent_id"],
            parent_agent=(
                f"conn:{self.connection(row['parent_id'], row['workspace_id'])['name']}"
                if row["parent_id"]
                else None
            ),
            runner=row["runner_kind"],
        )

    def _touch(self, row, now: datetime) -> None:
        last = _parse(row["last_used_at"])
        if last is not None and (now - last).total_seconds() < _LAST_USED_RESOLUTION_S:
            return
        with self._lock:
            self._conn.execute(
                "UPDATE connections SET last_used_at = ? WHERE id = ?", (_iso(now), row["id"])
            )

    def rule_checks(self, workspace_id):
        with self._lock:
            return dict(
                self._conn.execute(
                    "SELECT agent,mode FROM rule_checks WHERE workspace_id=?", (workspace_id,)
                )
            )

    def set_rule_check(self, workspace_id, agent, mode, principal, *, target_id):
        if mode not in ("default", "off", "warn", "enforce"):
            raise ControlError("invalid check mode")
        with self._lock, self._tx() as conn:
            if mode == "default":
                conn.execute(
                    "DELETE FROM rule_checks WHERE workspace_id=? AND agent=?",
                    (workspace_id, agent),
                )
            else:
                conn.execute(
                    "INSERT INTO rule_checks VALUES (?,?,?,?,?) ON CONFLICT(workspace_id,agent) "
                    "DO UPDATE SET mode=excluded.mode,updated_at=excluded.updated_at,updated_by=excluded.updated_by",
                    (workspace_id, agent, mode, _iso(_now()), principal.actor),
                )
            self.audit(
                action="rules.check",
                decision=mode,
                workspace_id=workspace_id,
                user_id=principal.user_id,
                connection_id=principal.connection_id,
                auth=principal.auth,
                target_ids=(target_id,),
            )

    def rule_stores(self, workspace_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM rule_stores WHERE workspace_id=?", (workspace_id,)
            ).fetchone()
            return dict(row) if row is not None else None

    def bind_rule_stores(self, workspace_id, rules_store_id, boards_store_id, *, accept=False):
        # A replacement must never win a race against the first binding.
        with self._lock, self._tx() as conn:
            if accept:
                conn.execute(
                    "INSERT INTO rule_stores VALUES (?,?,?) ON CONFLICT(workspace_id) DO UPDATE SET "
                    "rules_store_id=excluded.rules_store_id,boards_store_id=excluded.boards_store_id",
                    (workspace_id, rules_store_id, boards_store_id),
                )
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO rule_stores VALUES (?,NULL,NULL)", (workspace_id,)
                )
                for name, value in (
                    ("rules_store_id", rules_store_id),
                    ("boards_store_id", boards_store_id),
                ):
                    if value is not None:
                        conn.execute(
                            f"UPDATE rule_stores SET {name}=? WHERE workspace_id=? AND {name} IS NULL",
                            (value, workspace_id),
                        )
            return dict(
                conn.execute(
                    "SELECT * FROM rule_stores WHERE workspace_id=?", (workspace_id,)
                ).fetchone()
            )

    # ── audit log ──
    def audit(
        self,
        *,
        action: str,
        decision: str,
        workspace_id: Optional[str] = None,
        user_id: Optional[str] = None,
        connection_id: Optional[str] = None,
        auth: Optional[str] = None,
        tool: Optional[str] = None,
        reason: str = "",
        wing: Optional[str] = None,
        target_ids: Iterable[str] = (),
        recorded_at=None,
    ) -> int:
        """Append one entry and return its sequence number. Ids and decisions only."""
        ids = [str(t)[:200] for t in target_ids if t][:500]
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO audit_log(at, workspace_id, user_id, connection_id, auth, action, "
                "tool, decision, reason, wing, target_ids) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    _iso(recorded_at if recorded_at is not None else _now()),
                    workspace_id,
                    user_id,
                    connection_id,
                    auth,
                    action[:60],
                    tool[:120] if tool else tool,
                    decision[:20],
                    reason[:500],
                    wing[:200] if wing else wing,
                    json.dumps(ids),
                ),
            )
            return cursor.lastrowid

    def clear_decide(self, connection_id: str, *, reason: str, user_id=None) -> bool:
        """Remove stored app scopes and phone capabilities; True when one was removed
        (audited). Called when a connection turns into agent machinery or expires."""
        with self._lock:
            row = self._conn.execute(
                "SELECT id, workspace_id, user_id, auth, policy FROM connections WHERE id=?",
                (connection_id,),
            ).fetchone()
            if row is None:
                return False
            from commonplace import person_actions

            revoked = person_actions.revoke(self, row, user_id=user_id)
            try:
                policy = json.loads(row["policy"])
                scopes = list(policy.get("scopes", ()))
            except (TypeError, ValueError, AttributeError):
                return revoked
            gone = {DECIDE_SCOPE, *bots_grant.SCOPES} & set(scopes)
            if not gone:
                return revoked
            policy["scopes"] = sorted(set(scopes) - gone)
            self._conn.execute(
                "UPDATE connections SET policy=? WHERE id=?",
                (json.dumps(policy, sort_keys=True), row["id"]),
            )
            if DECIDE_SCOPE in gone:
                self.audit(
                    action="connection.decide.revoke",
                    decision="ok",
                    workspace_id=row["workspace_id"],
                    user_id=user_id or row["user_id"],
                    connection_id=row["id"],
                    auth=row["auth"],
                    reason=reason,
                )
            for scope in sorted(gone & set(bots_grant.SCOPES)):
                self._audit_bots(
                    row, user_id or row["user_id"], bots_grant.AUDIT_REVOKE, scope, reason
                )
            return True

    def audit_bounded(self, context, **fields):
        """Append through the coordinated writer with one remaining request budget."""
        if not self._lock.acquire(timeout=context.remaining()):
            raise TimeoutError()
        try:
            conn = self._conn
            previous = conn.execute("PRAGMA busy_timeout").fetchone()[0]
            try:
                wait = int(context.remaining() * 1000)
                conn.execute(f"PRAGMA busy_timeout={wait}")
                conn.set_progress_handler(
                    lambda: int(context.clock.monotonic() >= context.deadline), 100
                )
                self.audit(recorded_at=context.now, **fields)
                context.remaining()
            finally:
                conn.set_progress_handler(None, 0)
                conn.execute(f"PRAGMA busy_timeout={previous}")
        finally:
            self._lock.release()

    def audit_entries(self, workspace_ref: Optional[str] = None, limit: int = 100) -> list:
        sql = "SELECT * FROM audit_log"
        params: list = []
        if workspace_ref:
            sql += " WHERE workspace_id = ?"
            params.append(self.workspace(workspace_ref)["id"])
        sql += " ORDER BY seq DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            return self._conn.execute(sql, params).fetchall()
