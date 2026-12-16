"""The chat list: every thread listed, orchestrators found, old history fetched on request,
a week-silent thread needs a confirmation, and an old thread's history leaves the mirror."""

import time

import pytest

from commonplace.live import bridge, store as live_store
from tests._bots_helpers import bots_hub_fixture  # noqa: F401
from tests._commonplace_account_helpers import site_fixture  # noqa: F401


def iso(age_s=0):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - age_s))


def row(tid, title="Chat", age_s=0, **extra):
    return {
        "id": tid,
        "title": title,
        "project": "commonplace",
        "model": "claude-sonnet-5-5",
        "status": "idle",
        "can_send": True,
        "updated_at": iso(age_s),
        **extra,
    }


@pytest.fixture
def live(bots_hub):
    h = bots_hub
    h.bridge = h.hub.token(
        "live-bridge:mac", profile="slim", scopes=["agents:publish"], trust="trusted"
    )
    return h


def publish(h, threads=(), items=(), version="2"):
    status, body, _ = h.post(
        h.bridge,
        "/api/live/publish",
        {
            "host": "mac",
            "label": "Mac",
            "kinds": ["t3"],
            "version": version,
            "t3_url": "https://mac.example/t3",
            "threads": list(threads),
            "items": list(items),
        },
    )
    assert status == 200, body
    return body


def store_of(h):
    return live_store.open_live(h.hub.gateway, h.hub.workspace)


def chats(h, query=""):
    status, body, _ = h.get(h.owner, "/api/live/chats" + query)
    assert status == 200, body
    return body


def test_every_thread_is_listed_with_attention_on_top_and_pages(live):
    h = live
    publish(
        h,
        [row(f"t{n}", f"Chat {n}", age_s=86400 * n) for n in range(1, 8)]
        + [
            row("busy", "Running one", status="running"),
            row("asks", "Asks the owner", age_s=86400 * 30),
            row("old", "Archived one", age_s=86400 * 90, archived=True),
        ],
        [
            {
                "thread": "asks",
                "id": "a1",
                "ordinal": 1,
                "kind": "assistant",
                "text": "NEEDS-JEFFREY: pick one",
                "state": "completed",
            }
        ],
    )
    body = chats(h, "?limit=3")
    assert [t["id"] for t in body["attention"]] == ["mac/asks", "mac/busy"]
    assert [t["id"] for t in body["threads"]] == ["mac/t1", "mac/t2", "mac/t3"]
    assert (body["total"], body["next"]) == (7, 3)
    assert body["counts"] == {"all": 9, "orchestrators": 0, "archived": 1}
    assert body["hosts"][0]["t3_url"] == "https://mac.example/t3"
    rest = chats(h, "?limit=10&offset=3")
    assert rest["attention"] == [] and rest["next"] is None
    assert [t["id"] for t in rest["threads"]] == ["mac/t4", "mac/t5", "mac/t6", "mac/t7"]
    assert [t["id"] for t in chats(h, "?view=archived")["threads"]] == ["mac/old"]
    assert [t["id"] for t in chats(h, "?q=chat%206")["threads"]] == ["mac/t6"]
    assert [t["id"] for t in chats(h, "?q=pick")["threads"]] == ["mac/asks"]  # last line


def test_orchestrators_by_children_title_and_pin(live):
    h = live
    publish(h, [row("lead", "Board lead"), row("boss", "Big task"), row("plain", "Fix a bug")])
    rev = chats(h)["rev"]
    publish(h, [row("kid", "Subagent", parent="boss")])
    # The parent's row changes with its first child, so a stream reader sees it promoted.
    body = store_of(h).changes(rev)
    assert {t["id"]: t["orchestrator"] for t in body["threads"]}["mac/boss"] is True
    found = chats(h, "?view=orchestrators")["threads"]
    assert sorted(t["id"] for t in found) == ["mac/boss", "mac/lead"]
    assert [
        c["id"] for c in h.get(h.owner, "/api/live/thread?id=mac/boss")[1]["thread"]["children"]
    ] == ["mac/kid"]
    status, body, _ = h.post(h.owner, "/api/live/pin", {"thread": "mac/plain", "pinned": True})
    assert status == 200 and body["thread"]["pinned"] is True
    assert [t["id"] for t in chats(h)["attention"]] == ["mac/plain"]
    assert "mac/plain" in [t["id"] for t in chats(h, "?view=orchestrators")["threads"]]
    h.post(h.owner, "/api/live/pin", {"thread": "mac/plain", "pinned": False})
    assert chats(h)["attention"] == []


def test_a_week_silent_thread_needs_a_confirmation(live):
    h = live
    publish(h, [row("quiet", age_s=8 * 86400), row("fresh", age_s=6 * 86400)])
    status, body, _ = h.post(h.owner, "/api/live/send", {"thread": "mac/quiet", "text": "hi"})
    assert (status, body["code"]) == (409, "stale")
    assert "8 days" in body["error"]
    status, body, _ = h.post(
        h.owner, "/api/live/send", {"thread": "mac/quiet", "text": "hi", "confirm_stale": True}
    )
    assert status == 201, body
    status, _, _ = h.post(h.owner, "/api/live/send", {"thread": "mac/fresh", "text": "hi"})
    assert status == 201


def test_a_queued_message_can_be_cancelled_and_then_is_not_offered(live):
    h = live
    publish(h, [row("t1")])
    sent = h.post(h.owner, "/api/live/send", {"thread": "mac/t1", "text": "oops"})[1]["message"]
    status, body, _ = h.post(h.owner, "/api/live/cancel", {"id": sent["id"]})
    assert (status, body["message"]["state"]) == (200, "cancelled")
    assert h.get(h.bridge, "/api/live/outbox?host=mac&wait=0")[1]["messages"] == []
    assert h.post(h.owner, "/api/live/cancel", {"id": sent["id"]})[0] == 404


def test_opening_an_old_thread_asks_its_bridge_for_the_history(live, tmp_path):
    h = live

    class OldT3:
        def __init__(self):
            self.fetched = []

        def poll(self, now):
            return [row("old", "Old chat", age_s=40 * 86400)], []

        def fetch(self, native_id):
            self.fetched.append(native_id)
            return [
                {
                    "thread": native_id,
                    "id": "m1",
                    "ordinal": 1,
                    "kind": "assistant",
                    "text": "from long ago",
                    "state": "completed",
                }
            ]

        def send(self, native_id, text):
            raise AssertionError("a history request is never a message")

    fake = OldT3()
    b = bridge.Bridge(
        f"http://127.0.0.1:{h.hub.port}", h.bridge, "mac", "Mac", t3=fake, state_dir=tmp_path
    )
    b.tick()
    body = h.get(h.owner, "/api/live/thread?id=mac/old")[1]
    assert body["items"] == [] and body["fetch"]["kind"] == "fetch"
    again = h.get(h.owner, "/api/live/thread?id=mac/old")[1]["fetch"]
    assert again["id"] == body["fetch"]["id"]  # one open request, not one per look
    assert h.get(h.owner, "/api/live/thread?id=mac/old")[1]["outbox"] == []  # not a message
    assert b.deliver_once(wait=0) == 1
    assert fake.fetched == ["old"]
    b.tick()
    items = h.get(h.owner, "/api/live/thread?id=mac/old")[1]["items"]
    assert [i["text"] for i in items] == ["from long ago"]


def test_an_old_bridge_never_gets_a_history_request(live):
    h = live
    publish(h, [row("old", age_s=40 * 86400)], version="1")
    body = h.get(h.owner, "/api/live/thread?id=mac/old")[1]
    assert body["fetch"] == {
        "kind": "fetch",
        "thread": "mac/old",
        "state": "failed",
        "detail": "old bridge",
    }
    assert h.get(h.bridge, "/api/live/outbox?host=mac&wait=0")[1]["messages"] == []


def test_old_history_leaves_the_mirror_unless_opened(live):
    h = live
    threads = [
        row("old", age_s=30 * 86400),
        row("seen", age_s=30 * 86400),
        row("new"),
        row("cc", age_s=30 * 86400, source="claude-code", can_send=False),
    ]
    publish(h, threads)  # the first publish also runs the hourly expiry
    h.get(h.owner, "/api/live/thread?id=mac/seen")  # opened now: kept
    item = {"ordinal": 1, "kind": "assistant", "text": "hello", "state": "completed"}
    publish(h, threads, [{**item, "thread": t, "id": "m1"} for t in ("old", "seen", "new", "cc")])
    store = store_of(h)
    assert store.expire() == 1
    kept = {t: store.thread(f"mac/{t}")["items_kept"] for t in ("old", "seen", "new", "cc")}
    assert kept == {"old": 0, "seen": 1, "new": 1, "cc": 1}  # a transcript cannot be fetched again
    assert store.thread("mac/old")["last_text"] == "hello"  # still found by its last line


def test_the_t3_source_lists_every_thread_but_follows_only_recent_ones(monkeypatch, tmp_path):
    source = bridge.T3Source("t3", "/nonexistent", state_dir=tmp_path)
    shell = {
        "projects": [],
        "threads": [
            {"id": "new", "status": "completed", "updatedAt": iso()},
            {
                "id": "old",
                "status": "completed",
                "updatedAt": iso(60 * 86400),
                "pinnedAt": iso(),
                "lineage": {"parentThreadId": "new", "relationshipToParent": "subagent"},
            },
            {
                "id": "fork",
                "status": "completed",
                "updatedAt": iso(60 * 86400),
                "lineage": {"parentThreadId": "new", "relationshipToParent": "fork"},
            },
        ],
    }
    asked = []

    def get(path, timeout=20):
        if "shell" in path:
            return shell
        asked.append(path.split("/")[-2])
        return {"projection": {}}

    monkeypatch.setattr(source, "_get", get)
    threads, _ = source.poll(time.time())
    by_id = {t["id"]: t for t in threads}
    assert sorted(by_id) == ["fork", "new", "old"]
    assert (by_id["old"]["parent"], by_id["old"]["pinned"]) == ("new", True)
    assert by_id["fork"]["parent"] == ""  # a fork is not a subagent
    assert asked == ["new"]
    source.fetch("old")
    asked.clear()
    shell["threads"][1]["updatedAt"] = iso(59 * 86400)  # it changed after it was asked for
    source.poll(time.time())
    assert asked == ["old"]


def test_thread_rows_are_published_in_chunks_the_hub_accepts(live, tmp_path, monkeypatch):
    h = live
    monkeypatch.setattr(bridge, "MAX_THREAD_ROWS", 50)

    class ManyT3:
        def poll(self, now):
            return [row(f"t{n}", age_s=n) for n in range(120)], []

    b = bridge.Bridge(
        f"http://127.0.0.1:{h.hub.port}", h.bridge, "mac", t3=ManyT3(), state_dir=tmp_path
    )
    assert b.tick() == 120
    assert chats(h)["total"] == 120


def test_a_signal_notifies_the_owners_phone_without_its_words(live, monkeypatch):
    from commonplace.live import notify
    from commonplace.phone_push import config, schema, sender

    h = live
    db = h.hub.db
    schema.ensure(db)
    with db._lock, db._tx() as conn:
        conn.execute(
            "INSERT INTO phone_push_subscriptions (id,workspace_id,user_id,topic,from_seq,"
            "created_at) VALUES ('s1',?,?,'cptopic',0,'2026-12-16T00:00:00Z')",
            (h.hub.workspace, h.hub.admin),
        )
    monkeypatch.setattr(config, "load", lambda: config.Config(url="https://ntfy.example"))
    monkeypatch.setattr(h.hub.gateway, "phone_push", object(), raising=False)
    posts = []
    monkeypatch.setattr(
        sender,
        "post",
        lambda cfg, topic, body, **kw: posts.append((topic, body, kw)) or ("accepted", 200, None),
    )
    assert notify.deliver(h.hub.gateway, h.hub.workspace, "mac/t1", "NEEDS-JEFFREY") == [
        ("accepted", 200, None)
    ]
    topic, body, kw = posts[0]
    assert (topic, body, kw["priority"]) == ("cptopic", "Een agent vraagt je iets", "high")
    assert kw["click"].startswith("http")
    assert notify.deliver(h.hub.gateway, h.hub.workspace, "mac/t1", "INFO") == []


def test_an_overfull_backlog_drops_items_never_the_chat_list(tmp_path, monkeypatch):
    monkeypatch.setattr(bridge, "MAX_BACKLOG", 40)

    class Busy:
        def poll(self, now):
            items = [
                {"thread": "t0", "id": f"m{n}", "ordinal": n, "kind": "assistant", "text": "x"}
                for n in range(100)
            ]
            return [row(f"t{n}") for n in range(30)], items

    b = bridge.Bridge("http://127.0.0.1:9", "token", "mac", t3=Busy(), state_dir=tmp_path)
    with pytest.raises(OSError):
        b.tick()  # nobody listens: the hub is unreachable
    kinds = [k[0] for k in b.backlog]
    assert (kinds.count("t"), kinds.count("i")) == (30, 10)


def test_a_slow_thread_list_is_read_less_often(monkeypatch, tmp_path):
    source = bridge.T3Source("t3", "/nonexistent", state_dir=tmp_path)
    reads = []

    def get(path, timeout=20):
        reads.append(path)
        return {"projects": [], "threads": [{"id": "a", "status": "completed", "updatedAt": iso()}]}

    monkeypatch.setattr(source, "_get", get)
    now = time.time()
    source.poll(now)
    source._shell_cost = 10.0  # that read took ten seconds
    threads, items = source.poll(now + 5)
    assert [t["id"] for t in threads] == ["a"] and items == []
    assert len([r for r in reads if "shell" in r]) == 1
    source.poll(now + 25)
    assert len([r for r in reads if "shell" in r]) == 2


def test_history_the_host_cannot_send_again_never_leaves_the_mirror(live):
    """Only idle or failed threads the host still lists lose their copy; a settled, archived
    or vanished thread (reported as settled) keeps it, since it may be the only one left."""
    h = live
    old = 30 * 86400
    threads = [
        row("idle", age_s=old),
        row("failed", age_s=old, status="error"),
        row("settled", age_s=old, status="settled"),
        row("archived", age_s=old, status="settled", archived=True),
    ]
    publish(h, threads)  # the first publish also runs the hourly expiry
    item = {"ordinal": 1, "kind": "assistant", "text": "hello", "state": "completed"}
    names = ("idle", "failed", "settled", "archived")
    publish(h, threads, [{**item, "thread": t, "id": "m1"} for t in names])
    store = store_of(h)
    assert store.expire() == 2
    kept = {t: store.thread(f"mac/{t}")["items_kept"] for t in names}
    assert kept == {"idle": 0, "failed": 0, "settled": 1, "archived": 1}


def test_a_thread_without_a_readable_time_is_not_stale(live):
    h = live
    publish(h, [row("blank", updated_at=""), row("garbled", updated_at="yesterday-ish")])
    for tid in ("blank", "garbled"):
        status, body, _ = h.post(h.owner, "/api/live/send", {"thread": f"mac/{tid}", "text": "hi"})
        assert status == 201, body


def test_pin_and_cancel_refuse_a_body_that_is_not_an_object(live):
    h = live
    publish(h, [row("t1")])
    for path in ("/api/live/pin", "/api/live/cancel"):
        status, body, _ = h.post(h.owner, path, ["mac/t1"])
        assert status == 400, (path, body)
