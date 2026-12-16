"""Live agent threads: bridge publish, owner reads, SSE stream, chat outbox and MCP tools."""

import http.client
import json
import threading
import time

import pytest

from commonplace import events
from commonplace.account import deletion
from commonplace.live import store as live_store
from tests._bots_helpers import bots_hub_fixture  # noqa: F401
from tests._commonplace_account_helpers import site_fixture  # noqa: F401

THREAD = {
    "id": "mcp:abc",
    "title": "Fix login",
    "project": "commonplace",
    "provider": "claudeAgent",
    "model": "claude-opus-5-5",
    "status": "running",
    "can_send": True,
    "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),  # recent: sendable
}


def item(n, kind="assistant", text="working", state="completed"):
    return {
        "thread": "mcp:abc",
        "id": f"i{n}",
        "ordinal": n,
        "kind": kind,
        "text": text,
        "state": state,
    }


@pytest.fixture
def live(bots_hub):
    h = bots_hub
    h.bridge = h.hub.token(
        "live-bridge:mac", profile="slim", scopes=["agents:publish"], trust="trusted"
    )
    h.chief = h.hub.token(
        "grokbot",
        profile="standard",
        scopes=["memory:read", "threads:read", "agents:send"],
        trust="trusted",
    )
    h.reader = h.hub.token(
        "reader", profile="standard", scopes=["memory:read", "threads:read"], trust="standard"
    )
    return h


def publish(h, threads=(THREAD,), items=(), host="mac", token=None):
    return h.post(
        token or h.bridge,
        "/api/live/publish",
        {
            "host": host,
            "label": "Mac",
            "kinds": ["t3"],
            "threads": list(threads),
            "items": list(items),
        },
    )


def test_bridge_publishes_and_owner_reads(live):
    h = live
    status, body, _ = publish(h, items=[item(1, "user", "please fix"), item(2)])
    assert status == 200, body
    assert body["changed"] == {"hosts": 1, "threads": 1, "items": 2, "skipped": 0}
    status, body, _ = h.get(h.owner, "/api/live")
    assert status == 200
    assert [t["id"] for t in body["threads"]] == ["mac/mcp:abc"]
    assert body["threads"][0]["last_text"] == "working"
    assert body["hosts"][0]["online"] is True
    status, body, _ = h.get(h.owner, "/api/live/thread?id=mac/mcp:abc")
    assert [i["id"] for i in body["items"]] == ["i1", "i2"]
    # An unchanged republish changes nothing (no rev churn from a polling bridge).
    status, body, _ = publish(h, items=[item(1, "user", "please fix"), item(2)])
    assert body["changed"] == {"hosts": 1, "threads": 0, "items": 0, "skipped": 0}


def test_only_the_owner_reads_and_only_bridges_publish(live):
    h = live
    publish(h)
    assert h.get(h.member, "/api/live")[0] == 403
    assert h.get(h.other, "/api/live")[1]["threads"] == []  # another workspace sees nothing
    assert h.get(h.t1, "/api/live")[0] == 403  # a token without threads:read
    assert publish(h, token=h.chief)[0] == 403
    assert publish(h, token=h.owner)[0] == 403
    assert publish(h, host="Bad Host")[0] == 400


def test_secrets_are_redacted_before_storage(live):
    h = live
    publish(h, items=[item(1, "tool", "export GITHUB_TOKEN=ghp_" + "a" * 36)])
    text = h.get(h.owner, "/api/live/thread?id=mac/mcp:abc")[1]["items"][0]["text"]
    assert "ghp_" + "a" * 36 not in text


def test_signals_reach_status_and_events(live):
    h = live
    publish(h, items=[item(1, text="INFO: audit done"), item(2, text="NEEDS-JEFFREY: pick a name")])
    thread = h.get(h.owner, "/api/live")[1]["threads"][0]
    assert (thread["signal"], thread["signal_text"]) == ("NEEDS-JEFFREY", "pick a name")
    kinds = [e for e in events.recent(h.hub.db, h.hub.workspace, 50) if e["kind"] == "agent.signal"]
    assert [e["data"]["signal"] for e in kinds] == ["INFO", "NEEDS-JEFFREY"]
    assert all("pick a name" not in json.dumps(e) for e in kinds)  # events carry labels only
    # A streaming (running) message is not a signal until it completes.
    publish(h, items=[item(3, text="DONE: shipped", state="running")])
    assert h.get(h.owner, "/api/live")[1]["threads"][0]["signal"] == "NEEDS-JEFFREY"
    publish(h, items=[item(3, text="DONE: shipped")])
    assert h.get(h.owner, "/api/live")[1]["threads"][0]["signal"] == "DONE"


def test_chat_round_trip_through_the_outbox(live):
    h = live
    publish(h)
    status, body, _ = h.post(
        h.owner, "/api/live/send", {"thread": "mac/mcp:abc", "text": "status?"}
    )
    assert status == 201, body
    sent = body["message"]
    assert (sent["state"], sent["sender"]) == ("queued", "person:owner@example.com")
    status, body, _ = h.get(h.bridge, "/api/live/outbox?host=mac&wait=0")
    assert [m["text"] for m in body["messages"]] == ["status?"]
    assert body["messages"][0]["native_thread"] == "mcp:abc"
    assert h.get(h.bridge, "/api/live/outbox?host=mac&wait=0")[1]["messages"] == []  # claimed once
    status, body, _ = h.post(
        h.bridge, "/api/live/outbox/ack", {"host": "mac", "id": sent["id"], "ok": True}
    )
    assert body["message"]["state"] == "delivered"
    outbox = h.get(h.owner, "/api/live/thread?id=mac/mcp:abc")[1]["outbox"]
    assert [m["state"] for m in outbox] == ["delivered"]


def test_outbox_long_poll_wakes_on_send(live):
    h = live
    publish(h)
    got = {}

    def poll():
        got["body"] = h.get(h.bridge, "/api/live/outbox?host=mac&wait=10")[1]

    t = threading.Thread(target=poll)
    started = time.monotonic()
    t.start()
    time.sleep(0.3)
    h.post(h.owner, "/api/live/send", {"thread": "mac/mcp:abc", "text": "hi"})
    t.join(timeout=10)
    assert [m["text"] for m in got["body"]["messages"]] == ["hi"]
    assert time.monotonic() - started < 5


def test_send_refusals(live):
    h = live
    publish(h, threads=[{**THREAD, "can_send": False}])
    assert h.post(h.owner, "/api/live/send", {"thread": "mac/mcp:abc", "text": "x"})[0] == 400
    assert h.post(h.owner, "/api/live/send", {"thread": "mac/nope", "text": "x"})[0] == 404
    publish(h)
    assert h.post(h.reader, "/api/live/send", {"thread": "mac/mcp:abc", "text": "x"})[0] == 403
    assert h.post(h.member, "/api/live/send", {"thread": "mac/mcp:abc", "text": "x"})[0] == 403


def read_stream(h, auth, path, until, timeout=8):
    conn = http.client.HTTPConnection("127.0.0.1", h.hub.port, timeout=timeout)
    conn.request("GET", path, headers=auth)
    response = conn.getresponse()
    assert response.status == 200
    assert response.getheader("Content-Type").startswith("text/event-stream")
    frames, buf = [], b""
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline and not until(frames):
            chunk = response.fp.readline()
            if not chunk:
                break
            buf += chunk
            if chunk == b"\n" and b"data: " in buf:
                data = [line for line in buf.split(b"\n") if line.startswith(b"data: ")][0]
                frames.append(json.loads(data[6:]))
                buf = b""
            elif chunk == b"\n":
                buf = b""
    finally:
        conn.close()
    return frames


def test_stream_pushes_status_and_items_without_polling(live):
    h = live
    publish(h)
    rev = h.get(h.owner, "/api/live")[1]["rev"]

    def later():
        time.sleep(0.4)
        publish(h, threads=[{**THREAD, "status": "idle"}], items=[item(5, text="all done")])

    threading.Thread(target=later).start()
    frames = read_stream(
        h,
        h.owner,
        f"/api/live/stream?after={rev}&thread=mac/mcp:abc",
        lambda fs: any(f["items"] for f in fs) and any(f["threads"] for f in fs),
    )
    threads = [t for f in frames for t in f["threads"]]
    items = [i for f in frames for i in f["items"]]
    assert threads[-1]["status"] == "idle"
    assert [i["text"] for i in items] == ["all done"]


def test_mcp_tools_for_chief(live):
    h = live
    publish(h, items=[item(1, text="NEEDS-JEFFREY: approve deploy")])
    names = h.hub.tool_names(h.chief)
    assert {"live_status", "live_read", "live_send"} <= names
    assert "live_send" not in h.hub.tool_names(h.reader)  # standard trust cannot send
    status, _ = h.hub.call(h.chief, "live_status")
    assert status["threads"][0]["id"] == "mac/mcp:abc"
    assert status["signals"][0]["signal"] == "NEEDS-JEFFREY"
    read, _ = h.hub.call(h.chief, "live_read", thread="mac/mcp:abc")
    assert read["items"][0]["text"] == "NEEDS-JEFFREY: approve deploy"
    sent, _ = h.hub.call(h.chief, "live_send", thread="mac/mcp:abc", text="approved")
    assert sent["queued"]["sender"] == "agent:grokbot"
    assert h.get(h.bridge, "/api/live/outbox?host=mac")[1]["messages"][0]["text"] == "approved"


def test_mirror_keeps_the_newest_items(live, monkeypatch):
    h = live
    monkeypatch.setattr(live_store, "KEEP_ITEMS", 3)
    publish(h, items=[item(n) for n in range(1, 6)])
    ids = [i["id"] for i in h.get(h.owner, "/api/live/thread?id=mac/mcp:abc")[1]["items"]]
    assert ids == ["i3", "i4", "i5"]


def test_signal_parsing():
    assert live_store.signal_of("**DONE:** built it") == ("DONE", "built it")
    assert live_store.signal_of("text\nNEEDS-JEFFREY: login") == ("NEEDS-JEFFREY", "login")
    assert live_store.signal_of("nothing here") == (None, "")


def test_live_scopes_grant_only_live_scopes(live):
    h = live
    db = h.hub.db
    tok = h.hub.token("chief2", profile="standard", scopes=["memory:read"], trust="trusted")
    assert "live_send" not in h.hub.tool_names(tok)
    scopes = db.set_connection_live_scopes(
        "chief2",
        add=["agents:send", "threads:read"],
        actor=h.hub.admin,
        workspace_ref=h.hub.workspace,
    )
    assert {"agents:send", "threads:read"} <= set(scopes)
    assert "live_send" in h.hub.tool_names(tok)
    with pytest.raises(Exception, match="only agents:send"):
        db.set_connection_live_scopes(
            "chief2", add=["admin"], actor=h.hub.admin, workspace_ref=h.hub.workspace
        )
    with pytest.raises(Exception, match="owner"):
        db.set_connection_live_scopes(
            "chief2", remove=["agents:send"], actor=h.member_user, workspace_ref=h.hub.workspace
        )


def test_last_line_change_reaches_the_stream_cursor(live):
    h = live
    publish(h, items=[item(1, text="first")])
    rev = h.get(h.owner, "/api/live")[1]["rev"]
    publish(h, items=[item(2, text="final reply")])  # items only, no thread row
    status, body, _ = h.get(h.owner, "/api/live")
    changed = [t for t in body["threads"] if t["rev"] > rev]
    assert [t["last_text"] for t in changed] == ["final reply"]


def test_a_host_belongs_to_its_first_bridge(live):
    h = live
    publish(h)
    other = h.hub.token(
        "live-bridge:other", profile="slim", scopes=["agents:publish"], trust="trusted"
    )
    assert publish(h, token=other)[0] == 403
    assert h.get(other, "/api/live/outbox?host=mac&wait=0")[0] == 403
    assert publish(h, token=other, host="other-host")[0] == 200
    h.hub.db.revoke("live-bridge:mac", actor=h.hub.admin, workspace_ref=h.hub.workspace)
    assert publish(h, token=other)[0] == 200  # a revoked bridge's host can be taken over


def test_stream_count_is_capped(live, monkeypatch):
    from commonplace.live import routes

    h = live
    monkeypatch.setattr(routes, "MAX_STREAMS", 0)
    assert h.get(h.owner, "/api/live/stream?after=0")[0] == 429


def test_offline_host_threads_read_as_unknown(live, monkeypatch):
    h = live
    publish(h)
    real = time.time
    monkeypatch.setattr(live_store.time, "time", lambda: real() + live_store.HOST_OFFLINE_S + 5)
    thread = h.get(h.owner, "/api/live")[1]["threads"][0]
    assert (thread["status"], thread["detail"]) == ("unknown", "host offline")
    status, _ = h.hub.call(h.chief, "live_status")
    assert status["threads"] == []  # not reported as active to Chief


def test_publish_needs_a_trusted_bridge(live):
    from commonplace.policy import Policy

    assert not Policy.build(profile="slim", scopes=["agents:publish"], trust="standard").has_scope(
        "agents:publish"
    )


def test_one_click_pairing(live, monkeypatch):
    from commonplace import urls

    h = live
    monkeypatch.setattr(urls, "APP_URL", f"http://127.0.0.1:{h.hub.port}")
    assert h.post(h.member, "/api/live/hosts", {"host": "mac"})[0] == 403
    assert h.post(h.chief, "/api/live/hosts", {"host": "mac"})[0] == 403  # people only
    assert h.post(h.owner, "/api/live/hosts", {"host": "Bad Host"})[0] == 400
    status, body, _ = h.post(h.owner, "/api/live/hosts", {"host": "studio", "label": "Studio"})
    assert status == 201 and "| sh" in body["command"]
    path = body["command"].split("curl -fsSL '")[1].split("'")[0].split(str(h.hub.port), 1)[1]
    conn = http.client.HTTPConnection("127.0.0.1", h.hub.port, timeout=10)
    conn.request("GET", path)
    response = conn.getresponse()
    script = response.read().decode()
    assert response.status == 200 and "--install --env-file" in script
    token = script.split("COMMONPLACE_LIVE_TOKEN='", 1)[1].split("'", 1)[0]
    assert publish(h, token=token, host="studio")[0] == 200
    conn = http.client.HTTPConnection("127.0.0.1", h.hub.port, timeout=10)
    conn.request("GET", path)  # the code works once
    assert conn.getresponse().status == 404
    # Pairing the host again replaces its bridge.
    body = h.post(h.owner, "/api/live/hosts", {"host": "studio"})[1]
    path = body["command"].split("curl -fsSL '")[1].split("'")[0].split(str(h.hub.port), 1)[1]
    conn = http.client.HTTPConnection("127.0.0.1", h.hub.port, timeout=10)
    conn.request("GET", path)
    fresh = (
        conn.getresponse().read().decode().split("COMMONPLACE_LIVE_TOKEN='", 1)[1].split("'", 1)[0]
    )
    assert publish(h, token=token, host="studio")[0] == 401
    assert publish(h, token=fresh, host="studio")[0] == 200
    conn = http.client.HTTPConnection("127.0.0.1", h.hub.port, timeout=10)
    conn.request("GET", "/api/live/bridge.py")
    assert b"def install_service" in conn.getresponse().read()


def test_pairing_a_host_keeps_other_hosts_bridges(live, monkeypatch):
    from commonplace import urls
    from commonplace.live import pairing

    h = live
    monkeypatch.setattr(urls, "APP_URL", f"http://127.0.0.1:{h.hub.port}")
    owner = h.person(h.hub.admin)
    tokens = {}
    for host in ("mac-studio", "mac"):
        code = (
            pairing.create(h.hub.db, owner, host, "")["command"].split("code=", 1)[1].split("'")[0]
        )
        tokens[host] = pairing.redeem(h.hub.db, code)[4]
    assert publish(h, token=tokens["mac-studio"], host="mac-studio")[0] == 200
    assert publish(h, token=tokens["mac"], host="mac")[0] == 200
    assert "command -v python3" in pairing.create(h.hub.db, owner, "x", "")["command"]


def test_pairing_codes_are_exported_without_their_hash_and_leave_with_the_account(
    site, monkeypatch
):
    session = site.session(site.alice, site.alice_home)
    status, made = site.json("POST", "/api/live/hosts", session=session, body={"host": "laptop"})
    assert status == 201, made
    stored = site.rows("SELECT code_hash FROM live_pairings")[0]["code_hash"]
    archive = site.export(site.alice, site.alice_home)
    exported = archive.rows("account/live_pairings.ndjson")
    assert [(r["host"], r["code_hash"]) for r in exported] == [("laptop", "[redacted]")]
    code = made["command"].split("code=")[1].split("'")[0]
    assert stored not in archive.text() and code not in archive.text()
    monkeypatch.setenv("COMMONPLACE_ACCOUNT_DELETION", "on")
    body = {"confirm": "alice@example.test"}
    assert site.json("POST", "/api/account/deletion", session=session, body=body)[0] == 200
    assert deletion.purge(site.gateway, site.alice)["state"] == "purged"
    assert site.rows("SELECT * FROM live_pairings") == []
