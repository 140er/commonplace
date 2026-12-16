"""End to end: a message sent in Commonplace reaches a real T3 thread and its answer comes back.

Runs only on a machine with a running T3 server, against a thread made for the test:

    COMMONPLACE_LIVE_E2E_THREAD=<t3 thread id> uv run pytest tests/test_live_e2e_t3.py

Optional: COMMONPLACE_LIVE_E2E_T3 (CLI, default ``t3``), COMMONPLACE_LIVE_E2E_T3_HOME (default
``~/.t3``). The hub is a real gateway on a local port; the bridge is the shipped bridge code.
The thread's own model answers: nothing here picks a model.
"""

import os
import pwd
import secrets
import time

import pytest

from commonplace.live import bridge as live_bridge
from tests._bots_helpers import bots_hub_fixture  # noqa: F401
from tests._commonplace_account_helpers import site_fixture  # noqa: F401

THREAD = os.environ.get("COMMONPLACE_LIVE_E2E_THREAD", "")
# The test suite points HOME at a temporary directory; T3 lives in the real one.
REAL_HOME = pwd.getpwuid(os.getuid()).pw_dir
T3_HOME = os.environ.get("COMMONPLACE_LIVE_E2E_T3_HOME", os.path.join(REAL_HOME, ".t3"))

pytestmark = pytest.mark.skipif(not THREAD, reason="needs COMMONPLACE_LIVE_E2E_THREAD")


def test_send_reaches_t3_and_the_answer_comes_back(bots_hub, tmp_path, monkeypatch):
    h = bots_hub
    monkeypatch.setenv("HOME", REAL_HOME)  # the t3 CLI reads its login from the real home
    token = h.hub.token(
        "live-bridge:e2e", profile="slim", scopes=["agents:publish"], trust="trusted"
    )
    t3 = live_bridge.T3Source(
        os.environ.get("COMMONPLACE_LIVE_E2E_T3", "t3"),
        T3_HOME,
        state_dir=tmp_path,
    )
    bridge = live_bridge.Bridge(
        f"http://127.0.0.1:{h.hub.port}", token, "e2e", t3=t3, state_dir=tmp_path
    )
    bridge.tick()
    tid = f"e2e/{THREAD}"
    status, body, _ = h.get(h.owner, f"/api/live/thread?id={tid}")
    assert status == 200, f"test thread not published: {body}"

    word = "pong-" + secrets.token_hex(3)
    status, body, _ = h.post(
        h.owner,
        "/api/live/send",
        {"thread": tid, "text": f"Automatische test. Antwoord alleen met: {word}"},
    )
    assert status == 201, body
    started = time.monotonic()
    assert bridge.deliver_once(wait=0) == 1
    delivered = time.monotonic() - started
    outbox = h.get(h.owner, f"/api/live/thread?id={tid}")[1]["outbox"]
    assert outbox[-1]["state"] == "delivered", outbox[-1]

    deadline = time.monotonic() + 180
    answer = None
    while answer is None and time.monotonic() < deadline:
        bridge.tick()
        items = h.get(h.owner, f"/api/live/thread?id={tid}")[1]["items"]
        answer = next(
            (i for i in items if i["kind"] == "assistant" and word in (i.get("text") or "")),
            None,
        )
        if answer is None:
            time.sleep(2)
    assert answer, "no answer from the thread within 180 s"
    print(f"delivered in {delivered:.1f}s, answered in {time.monotonic() - started:.1f}s")


OLD = os.environ.get("COMMONPLACE_LIVE_E2E_OLD_THREAD", "")


@pytest.mark.skipif(not OLD, reason="needs COMMONPLACE_LIVE_E2E_OLD_THREAD")
def test_opening_a_real_old_thread_fetches_its_history(bots_hub, tmp_path, monkeypatch):
    """Read only: the old thread is listed without its history, and opening it fetches that
    history from the host. Nothing is sent into it."""
    h = bots_hub
    monkeypatch.setenv("HOME", REAL_HOME)
    token = h.hub.token(
        "live-bridge:e2e", profile="slim", scopes=["agents:publish"], trust="trusted"
    )
    t3 = live_bridge.T3Source(
        os.environ.get("COMMONPLACE_LIVE_E2E_T3", "t3"), T3_HOME, state_dir=tmp_path
    )
    t3.send = None  # a history request must never become a message
    bridge = live_bridge.Bridge(
        f"http://127.0.0.1:{h.hub.port}", token, "e2e", t3=t3, state_dir=tmp_path
    )
    started = time.monotonic()
    bridge.tick()
    listed = time.monotonic() - started
    listing = h.get(h.owner, "/api/live/chats?limit=1")[1]
    tid = f"e2e/{OLD}"
    status, body, _ = h.get(h.owner, f"/api/live/thread?id={tid}")
    assert status == 200, body
    assert body["items"] == [] and body["fetch"]["kind"] == "fetch"
    started = time.monotonic()
    assert bridge.deliver_once(wait=0) == 1
    bridge.tick()
    items = h.get(h.owner, f"/api/live/thread?id={tid}")[1]["items"]
    fetched = time.monotonic() - started
    assert items, "no history came back"
    print(
        f"listed {listing['counts']['all']} threads in {listed:.1f}s;"
        f" history of {tid}: {len(items)} items in {fetched:.1f}s"
    )
