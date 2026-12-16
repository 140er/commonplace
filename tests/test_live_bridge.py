"""Live bridge: T3 item mapping, Claude Code transcripts, and publish/deliver against a real hub."""

import json
import time

import pytest

from commonplace.live import bridge
from tests._bots_helpers import bots_hub_fixture  # noqa: F401


def entry(position, **item):
    return {
        "position": position,
        "sourceThreadId": "t1",
        "item": {"id": f"x{position}", "threadId": "t1", **item},
    }


def test_t3_items_map_to_live_kinds():
    user = bridge.t3_item(entry(0, type="user_message", text="fix it", status="completed"))
    reply = bridge.t3_item(entry(1, type="assistant_message", text="on it", streaming=True))
    tool = bridge.t3_item(
        entry(
            2,
            type="command_execution",
            input="ls",
            output="a",
            outputIndicatesFailure=True,
            status="completed",
        )
    )
    assert (user["kind"], user["text"], user["ordinal"]) == ("user", "fix it", 0)
    assert (reply["kind"], reply["state"]) == ("assistant", "running")
    assert (tool["kind"], tool["title"], tool["text"], tool["state"]) == (
        "tool",
        "Command",
        "ls\na",
        "failed",
    )
    assert bridge.t3_item(entry(3, type="checkpoint")) is None
    assert bridge.t3_item(entry(4, type="reasoning", text="")) is None


@pytest.mark.parametrize(
    "thread,expected",
    [
        ({"status": "running"}, ("running", "")),
        ({"status": "completed"}, ("idle", "")),
        ({"status": "failed", "lastErrorClass": "usage_limit"}, ("error", "usage_limit")),
        (
            {"status": "running", "pendingRuntimeRequest": {"type": "approval"}},
            ("waiting", "waiting for approval"),
        ),
        ({"status": "completed", "settledAt": "2026-12-14T00:00:00Z"}, ("settled", "")),
    ],
)
def test_t3_status(thread, expected):
    assert bridge._status(thread) == expected


def test_claude_code_transcripts_skip_t3_sessions(tmp_path):
    project = tmp_path / "-Users-me-work-app"
    project.mkdir()
    own = project / "s1.jsonl"
    lines = [
        {
            "type": "user",
            "entrypoint": "cli",
            "cwd": "/Users/me/work/app",
            "uuid": "u1",
            "message": {"content": "add a test"},
        },
        {
            "type": "assistant",
            "uuid": "a1",
            "message": {
                "model": "claude-opus-5-5",
                "content": [
                    {"type": "text", "text": "Adding it."},
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "Bash",
                        "input": {"command": "pytest -q"},
                    },
                ],
            },
        },
    ]
    own.write_text("".join(json.dumps(line) + "\n" for line in lines))
    (project / "s2.jsonl").write_text(
        json.dumps({"type": "user", "entrypoint": "sdk-ts", "message": {"content": "x"}}) + "\n"
    )
    source = bridge.ClaudeSource(str(tmp_path))
    threads, items = source.poll(time.time())
    assert [t["id"] for t in threads] == ["cc:s1"]
    assert (threads[0]["title"], threads[0]["project"], threads[0]["status"]) == (
        "add a test",
        "app",
        "running",
    )
    assert [(i["kind"], i["text"]) for i in items] == [
        ("user", "add a test"),
        ("assistant", "Adding it."),
        ("tool", "pytest -q"),
    ]
    assert source.poll(time.time()) == ([], [])  # nothing new


class FakeT3:
    def __init__(self):
        self.status = "running"
        self.items = [
            {
                "thread": "t1",
                "id": "m1",
                "ordinal": 1,
                "kind": "assistant",
                "text": "INFO: started",
                "state": "completed",
                "title": "",
                "at": "",
            }
        ]
        self.sent = []

    def poll(self, now):
        thread = {
            "id": "t1",
            "title": "Build",
            "status": self.status,
            "can_send": True,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        return [thread], list(self.items)

    def send(self, native_id, text):
        self.sent.append((native_id, text))


def test_bridge_publishes_once_and_delivers_chat(bots_hub, tmp_path):
    h = bots_hub
    token = h.hub.token(
        "live-bridge:mac", profile="slim", scopes=["agents:publish"], trust="trusted"
    )
    fake = FakeT3()
    b = bridge.Bridge(
        f"http://127.0.0.1:{h.hub.port}", token, "mac", "Mac", t3=fake, state_dir=tmp_path
    )
    assert b.tick() == 2
    assert b.tick() == 0  # unchanged rows are not sent again
    fake.status = "idle"
    assert b.tick() == 1
    listing = h.get(h.owner, "/api/live")[1]
    assert [(t["id"], t["status"], t["signal"]) for t in listing["threads"]] == [
        ("mac/t1", "idle", "INFO")
    ]
    h.post(h.owner, "/api/live/send", {"thread": "mac/t1", "text": "keep going"})
    assert b.deliver_once(wait=0) == 1
    assert fake.sent == [("t1", "keep going")]
    outbox = h.get(h.owner, "/api/live/thread?id=mac/t1")[1]["outbox"]
    assert [m["state"] for m in outbox] == ["delivered"]


def test_a_failed_publish_is_retried_not_lost(bots_hub, monkeypatch, tmp_path):
    h = bots_hub
    token = h.hub.token(
        "live-bridge:mac", profile="slim", scopes=["agents:publish"], trust="trusted"
    )
    fake = FakeT3()
    b = bridge.Bridge(
        f"http://127.0.0.1:{h.hub.port}", token, "mac", "Mac", t3=fake, state_dir=tmp_path
    )
    real = bridge._request
    calls = []

    def flaky(url, **kw):
        calls.append(url)
        if len(calls) == 1:
            raise bridge.HttpError(502, "bad gateway")
        return real(url, **kw)

    monkeypatch.setattr(bridge, "_request", flaky)
    with pytest.raises(bridge.HttpError):
        b.tick()
    fake.items = []  # the source already moved its cursor past the item
    assert b.tick() == 2
    items = h.get(h.owner, "/api/live/thread?id=mac/t1")[1]["items"]
    assert [i["id"] for i in items] == ["m1"]


def test_vanished_t3_threads_are_settled(monkeypatch, tmp_path):
    source = bridge.T3Source("t3", "/nonexistent", state_dir=tmp_path)
    shells = [
        {
            "projects": [],
            "threads": [{"id": "a", "status": "running", "updatedAt": "2026-12-14T10:00:00Z"}],
        },
        {"projects": [], "threads": []},
    ]
    monkeypatch.setattr(
        source, "_get", lambda path, **kw: shells.pop(0) if "shell" in path else {"projection": {}}
    )
    first, _ = source.poll(time.time())
    assert first[0]["status"] == "running"
    second, _ = source.poll(time.time())
    assert [(t["id"], t["status"]) for t in second] == [("a", "settled")]


def test_items_are_batched_under_the_body_cap(bots_hub, monkeypatch, tmp_path):
    h = bots_hub
    token = h.hub.token(
        "live-bridge:mac", profile="slim", scopes=["agents:publish"], trust="trusted"
    )
    fake = FakeT3()
    fake.items = [
        {
            "thread": "t1",
            "id": f"m{n}",
            "ordinal": n,
            "kind": "tool",
            "text": "x" * 8000,
            "state": "completed",
            "title": "",
            "at": "",
        }
        for n in range(200)
    ]
    b = bridge.Bridge(
        f"http://127.0.0.1:{h.hub.port}", token, "mac", "Mac", t3=fake, state_dir=tmp_path
    )
    assert b.tick() == 201
    assert len(h.get(h.owner, "/api/live/thread?id=mac/t1&limit=1000")[1]["items"]) == 200


def test_a_message_is_never_sent_twice_across_a_restart(bots_hub, tmp_path, monkeypatch):
    from commonplace.live import store as live_store

    h = bots_hub
    token = h.hub.token(
        "live-bridge:mac", profile="slim", scopes=["agents:publish"], trust="trusted"
    )
    fake = FakeT3()
    url = f"http://127.0.0.1:{h.hub.port}"
    b = bridge.Bridge(url, token, "mac", "Mac", t3=fake, state_dir=tmp_path)
    b.tick()
    h.post(h.owner, "/api/live/send", {"thread": "mac/t1", "text": "once"})
    monkeypatch.setattr(b, "_ack", lambda *a: None)  # the ack is lost, then the bridge stops
    assert b.deliver_once(wait=0) == 1
    assert fake.sent == [("t1", "once")]
    monkeypatch.setattr(live_store, "RECLAIM_S", -1)  # the hub offers it again
    again = bridge.Bridge(url, token, "mac", "Mac", t3=fake, state_dir=tmp_path)
    assert again.deliver_once(wait=0) == 1
    assert fake.sent == [("t1", "once")]  # not sent a second time
    assert h.get(h.owner, "/api/live/thread?id=mac/t1")[1]["outbox"][0]["state"] == "delivered"


def test_env_values_with_quotes_round_trip(tmp_path):
    from commonplace.live import service

    path = tmp_path / "env"
    path.write_text(service.render_env({"COMMONPLACE_LIVE_LABEL": "Jeffrey's Mac"}))
    assert bridge.read_env_file(path) == {"COMMONPLACE_LIVE_LABEL": "Jeffrey's Mac"}


def test_rows_the_hub_refuses_do_not_block_the_rest(bots_hub, tmp_path):
    h = bots_hub
    token = h.hub.token(
        "live-bridge:mac", profile="slim", scopes=["agents:publish"], trust="trusted"
    )
    fake = FakeT3()
    b = bridge.Bridge(
        f"http://127.0.0.1:{h.hub.port}", token, "mac", "Mac", t3=fake, state_dir=tmp_path
    )
    b.tick()
    fake.items.append(
        {"thread": "unknown-thread", "id": "x", "kind": "assistant", "text": "orphan"}
    )
    b.tick()  # the hub skips items of a thread it never saw; nothing is retried
    assert not b.backlog
    fake.items.append(
        {
            "thread": "t1",
            "id": "m2",
            "ordinal": 2,
            "kind": "assistant",
            "text": "next",
            "state": "completed",
            "title": "",
            "at": "",
        }
    )
    fake.items = [i for i in fake.items if i["thread"] == "t1"]
    assert b.tick() == 1


def test_a_thread_that_vanished_while_the_bridge_was_down_is_settled(monkeypatch, tmp_path):
    before = bridge.T3Source("t3", "/nonexistent", state_dir=tmp_path)
    shell = {
        "projects": [],
        "threads": [{"id": "b", "status": "running", "updatedAt": "2026-12-14T10:00:00Z"}],
    }
    monkeypatch.setattr(
        before, "_get", lambda path, **kw: shell if "shell" in path else {"projection": {}}
    )
    before.poll(time.time())
    after = bridge.T3Source("t3", "/nonexistent", state_dir=tmp_path)  # the bridge restarted
    monkeypatch.setattr(after, "_get", lambda path, **kw: {"projects": [], "threads": []})
    threads, _ = after.poll(time.time())
    assert [(t["id"], t["status"]) for t in threads] == [("b", "settled")]


def test_a_refused_row_drops_alone(bots_hub, tmp_path, monkeypatch):
    h = bots_hub
    token = h.hub.token(
        "live-bridge:mac", profile="slim", scopes=["agents:publish"], trust="trusted"
    )
    fake = FakeT3()
    fake.items = [
        {
            "thread": "t1",
            "id": f"ok{n}",
            "ordinal": n,
            "kind": "assistant",
            "text": f"good {n}",
            "state": "completed",
            "title": "",
            "at": "",
        }
        for n in range(5)
    ] + [
        {"thread": "t1", "id": None, "kind": "assistant", "text": "bad"}
    ]  # the hub refuses this one
    monkeypatch.setattr(
        bridge.Bridge,
        "_queue",
        lambda self, kind, rows, key: [
            self.backlog.__setitem__((kind, str(i) + kind), (str(i), r)) for i, r in enumerate(rows)
        ],
    )
    b = bridge.Bridge(
        f"http://127.0.0.1:{h.hub.port}", token, "mac", "Mac", t3=fake, state_dir=tmp_path
    )
    assert b.tick() == 6  # the thread and five good items
    assert not b.backlog
    assert len(h.get(h.owner, "/api/live/thread?id=mac/t1")[1]["items"]) == 5


def test_a_transcript_without_entrypoint_is_given_up_then_rechecked(tmp_path):
    project = tmp_path / "p"
    project.mkdir()
    path = project / "s.jsonl"
    path.write_text(json.dumps({"type": "queue-operation"}) + "\n")
    source = bridge.ClaudeSource(str(tmp_path))
    now = time.time()
    assert source.poll(now) == ([], [])
    assert source.poll(now + 601) == ([], [])  # ten minutes without an entrypoint: given up
    assert source.files[str(path)]["skip"] == "unknown"
    with path.open("a") as fh:
        fh.write(
            json.dumps(
                {"type": "user", "entrypoint": "cli", "uuid": "u", "message": {"content": "hi"}}
            )
            + "\n"
        )
    threads, items = source.poll(now + 602)
    assert [t["id"] for t in threads] == ["cc:s"] and [i["text"] for i in items] == ["hi"]


def test_a_delivered_id_that_cannot_be_saved_is_not_sent(bots_hub, tmp_path, monkeypatch):
    h = bots_hub
    token = h.hub.token(
        "live-bridge:mac", profile="slim", scopes=["agents:publish"], trust="trusted"
    )
    fake = FakeT3()
    b = bridge.Bridge(
        f"http://127.0.0.1:{h.hub.port}", token, "mac", "Mac", t3=fake, state_dir=tmp_path
    )
    b.tick()
    h.post(h.owner, "/api/live/send", {"thread": "mac/t1", "text": "later"})

    def disk_full():
        raise OSError("disk full")

    monkeypatch.setattr(b, "_save_delivered", disk_full)
    assert b.deliver_once(wait=0) == 1
    assert fake.sent == [] and not b.delivered  # left for the next offer, not marked as sending


class OnceT3(FakeT3):
    """Reports each item once, like a source whose cursor moved past it."""

    def poll(self, now):
        threads, items = super().poll(now)
        self.items = []
        return threads, items


def test_refused_rows_never_take_good_rows_with_them(bots_hub, tmp_path, monkeypatch):
    h = bots_hub
    token = h.hub.token(
        "live-bridge:mac", profile="slim", scopes=["agents:publish"], trust="trusted"
    )
    fake = OnceT3()
    good = [
        {
            "thread": "t1",
            "id": f"g{n}",
            "ordinal": n,
            "kind": "assistant",
            "text": "ok",
            "state": "completed",
            "title": "",
            "at": "",
        }
        for n in range(300)
    ]
    fake.items = (
        good[:150] + [{"thread": "t1", "id": None, "kind": "assistant", "text": "bad"}] + good[150:]
    )
    b = bridge.Bridge(
        f"http://127.0.0.1:{h.hub.port}", token, "mac", "Mac", t3=fake, state_dir=tmp_path
    )
    for _ in range(3):
        b.tick()
    items = h.get(h.owner, "/api/live/thread?id=mac/t1&limit=1000")[1]["items"]
    assert len(items) == 300  # a depth cap would have dropped the bad row's neighbours
    assert not b.backlog


def test_a_starved_split_shrinks_chunks_until_the_bad_row_is_alone(bots_hub, tmp_path, monkeypatch):
    h = bots_hub
    token = h.hub.token(
        "live-bridge:mac", profile="slim", scopes=["agents:publish"], trust="trusted"
    )
    fake = OnceT3()
    fake.items = [
        {
            "thread": "t1",
            "id": f"g{n}",
            "ordinal": n,
            "kind": "assistant",
            "text": "ok",
            "state": "completed",
            "title": "",
            "at": "",
        }
        for n in range(40)
    ] + [{"thread": "t1", "id": None, "kind": "assistant", "text": "bad"}]
    monkeypatch.setattr(bridge, "MAX_POSTS", 6)  # too few requests to isolate it in one tick
    b = bridge.Bridge(
        f"http://127.0.0.1:{h.hub.port}", token, "mac", "Mac", t3=fake, state_dir=tmp_path
    )
    for _ in range(30):
        b.tick()
    assert len(h.get(h.owner, "/api/live/thread?id=mac/t1&limit=1000")[1]["items"]) == 40
    assert not b.backlog
