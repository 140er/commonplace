"""One-click host pairing: the owner clicks Add host, runs one command, the bridge starts.

``POST /api/live/hosts {host, label}`` (a signed-in owner) returns a one-time command:

    curl -fsSL '<app>/api/live/install?code=<code>' | sh

The code is valid for :data:`CODE_TTL_S` and works once; only its hash is stored. Redeeming
it (``GET /api/live/install``, no sign-in: the code is the credential) mints the host's bridge
connection (scope ``agents:publish`` only, trusted, owner as holder) at that moment and answers
a shell script that downloads ``/api/live/bridge.py``, writes the private env file and starts
the bridge as a user service. A host paired again replaces its earlier bridge connection.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import time
from pathlib import Path

from commonplace import urls
from commonplace.http_util import query, read_json, require_principal, send_json, send_text
from commonplace.live import bridge
from commonplace.policy import Policy

CODE_TTL_S = 600
TOKEN_DAYS = 365
HOST_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
LABEL_RE = re.compile(r"^[A-Za-z0-9 ._-]{0,40}$")
SCHEMA = """
CREATE TABLE IF NOT EXISTS live_pairings (
    code_hash TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    host TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    expires_at REAL NOT NULL,
    used_at REAL
);
"""


def ensure_schema(db) -> None:
    with db._lock:
        db._conn.executescript(SCHEMA)


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def create(db, principal, host: str, label: str, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    code = secrets.token_urlsafe(24)
    with db._lock:
        db._conn.execute("DELETE FROM live_pairings WHERE expires_at < ?", (now - 86400,))
        db._conn.execute(
            "INSERT INTO live_pairings (code_hash,workspace_id,user_id,host,label,expires_at) "
            "VALUES (?,?,?,?,?,?)",
            (_hash(code), principal.workspace_id, principal.user_id, host, label, now + CODE_TTL_S),
        )
    url = f"{urls.APP_URL}/api/live/install?code={code}"
    # python3 is checked before the one-time code is spent.
    command = f"command -v python3 >/dev/null || {{ echo 'python3 is required'; exit 1; }}; curl -fsSL '{url}' | sh"
    return {"host": host, "command": command, "expires_in": CODE_TTL_S}


def redeem(db, code: str, now: float | None = None):
    """Consume a code once. Returns (workspace_id, user_id, host, label, token) or None."""
    now = time.time() if now is None else now
    with db._lock:
        row = db._conn.execute(
            "UPDATE live_pairings SET used_at=? WHERE code_hash=? AND used_at IS NULL "
            "AND expires_at>=? RETURNING workspace_id, user_id, host, label",
            (now, _hash(code), now),
        ).fetchone()
    if row is None:
        return None
    ws, user, host, label = row["workspace_id"], row["user_id"], row["host"], row["label"]
    prefix = f"live-bridge:{host}:"  # the colon keeps "mac" from matching "mac-studio"
    for conn in db.connections(ws):
        if (conn["name"] == prefix[:-1] or conn["name"].startswith(prefix)) and not conn[
            "revoked_at"
        ]:
            db.revoke(conn["id"], actor=user, workspace_ref=ws)
    _cid, token = db.create_token(
        workspace_ref=ws,
        user_ref=user,
        name=f"{prefix}{secrets.token_hex(3)}",
        client="commonplace-live",
        policy=Policy.build(profile="slim", tools=[], scopes=["agents:publish"], trust="trusted"),
        actor=user,
        expires_days=TOKEN_DAYS,
    )
    return ws, user, host, label, token


def _sh(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def install_script(hub: str, host: str, label: str, token: str) -> str:
    env = (
        f"COMMONPLACE_URL={_sh(hub)}\n"
        f"COMMONPLACE_LIVE_TOKEN={_sh(token)}\n"
        f"COMMONPLACE_LIVE_HOST={_sh(host)}\n"
        f"COMMONPLACE_LIVE_LABEL={_sh(label or host)}\n"
        "COMMONPLACE_LIVE_T3='auto'\n"
    )
    return f"""#!/bin/sh
# Commonplace live bridge for host {host}. Generated once; the code that fetched it is spent.
set -eu
umask 077
D="$HOME/.commonplace/live"
mkdir -p "$D"
chmod 700 "$HOME/.commonplace" "$D"
curl -fsSL {_sh(hub + "/api/live/bridge.py")} -o "$D/bridge.py.tmp"
mv "$D/bridge.py.tmp" "$D/bridge.py"
cat > "$D/bridge.env" <<'COMMONPLACE_ENV'
{env}COMMONPLACE_ENV
PY=$(command -v python3 || true)
[ -n "$PY" ] || {{ echo "python3 is required" >&2; exit 1; }}
"$PY" -I "$D/bridge.py" --install --env-file "$D/bridge.env"
echo "Commonplace live: {host} connected"
"""


def install(gateway) -> None:
    ensure_schema(gateway.db)

    def hosts(h):
        principal = require_principal(gateway, h)
        if principal is None:
            return
        if not principal.person or principal.role != "owner":
            send_json(h, 403, {"error": "Only the workspace owner adds hosts"})
            return
        try:
            data = read_json(h)
        except ValueError:
            return
        host = str(data.get("host") or "").strip().lower()
        label = str(data.get("label") or "").strip()
        if not HOST_RE.match(host):
            send_json(h, 400, {"error": "Host: a-z, 0-9 and -, up to 40"})
            return
        if not LABEL_RE.match(label):
            send_json(h, 400, {"error": "Label: letters, digits, space . _ -, up to 40"})
            return
        send_json(h, 201, create(gateway.db, principal, host, label))

    def redeem_route(h):
        code = query(h).get("code", "")
        found = redeem(gateway.db, code) if 20 <= len(code) <= 80 else None
        if found is None:
            send_text(
                h, 404, "echo 'This link expired or was used; add the host again.' >&2; exit 1\n"
            )
            return
        _ws, _user, host, label, token = found
        send_text(
            h,
            200,
            install_script(urls.APP_URL, host, label, token),
            "text/x-shellscript; charset=utf-8",
        )

    def bridge_file(h):
        send_text(h, 200, Path(bridge.__file__).read_text(), "text/x-python; charset=utf-8")

    gateway.add_route("POST", "/api/live/hosts", hosts)
    gateway.add_route("GET", "/api/live/install", redeem_route)
    gateway.add_route("GET", "/api/live/bridge.py", bridge_file)
