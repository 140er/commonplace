"""The chat app in a phone-sized browser against a real gateway: straight to the chat list
after sign-in, never a model choice, every chat findable, and talking to one end to end.

Needs Playwright (skipped without it). Screenshots go to ``CHAT_APP_SHOTS`` when set."""

import os
import re
import time
from pathlib import Path

import pytest

from commonplace import sessions
from commonplace.live import bridge
from tests._bots_helpers import bots_hub_fixture  # noqa: F401
from tests._commonplace_account_helpers import site_fixture  # noqa: F401

MODEL_CHOICE = re.compile(
    r"choose a model|pick a model|geen model|kies een model|model kiezen", re.I
)


def iso(age_s=0):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - age_s))


class FakeHost:
    """A host with chats of every kind; it records what is delivered to it."""

    def __init__(self):
        self.sent = []
        self.threads = [
            self.row("lead", "Board lead", 3600, status="running"),
            self.row("ask", "Login fix", 7200),
            self.row("old", "Search rewrite", 40 * 86400),
            self.row("cc", "Terminal session", 600, source="claude-code", can_send=False),
        ] + [self.row(f"t{n}", f"Chat number {n}", 86400 * n) for n in range(1, 70)]
        self.items = [
            {"thread": "ask", "id": "a1", "ordinal": 1, "kind": "user", "text": "Fix login"},
            {
                "thread": "ask",
                "id": "a2",
                "ordinal": 2,
                "kind": "assistant",
                "text": "NEEDS-JEFFREY: Apple or Google first?",
                "state": "completed",
            },
            {"thread": "cc", "id": "c1", "ordinal": 1, "kind": "assistant", "text": "Done."},
        ]

    @staticmethod
    def row(tid, title, age_s, **extra):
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

    def poll(self, now):
        items, self.items = self.items, []
        return list(self.threads), items

    def fetch(self, native_id):
        return [
            {
                "thread": native_id,
                "id": "h1",
                "ordinal": 1,
                "kind": "assistant",
                "text": "History from long ago",
                "state": "completed",
            }
        ]

    def send(self, native_id, text):
        self.sent.append((native_id, text))


def test_the_chat_app_on_a_phone(bots_hub, tmp_path):
    pw = pytest.importorskip("playwright.sync_api")
    h = bots_hub
    shots = Path(os.environ.get("CHAT_APP_SHOTS") or tmp_path)
    shots.mkdir(parents=True, exist_ok=True)
    token = h.hub.token(
        "live-bridge:mac", profile="slim", scopes=["agents:publish"], trust="trusted"
    )
    host = FakeHost()
    b = bridge.Bridge(
        f"http://127.0.0.1:{h.hub.port}", token, "mac", "Mac", t3=host, state_dir=tmp_path
    )
    b.tick()
    session = h.owner["Cookie"].split("=", 1)[1]
    base = f"http://127.0.0.1:{h.hub.port}"
    timings = {}
    with pw.sync_playwright() as manager:
        browser = manager.chromium.launch()
        context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True)
        context.add_cookies([{"name": sessions.COOKIE, "value": session, "url": base}])
        page = context.new_page()
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        dialogs = []

        def answer(dialog):
            dialogs.append(dialog.message)
            dialog.accept()

        page.on("dialog", answer)

        # Signed in: the chat list comes first, with nothing in between.
        started = time.monotonic()
        page.goto(base + "/app/")
        page.locator("a.row").first.wait_for()
        timings["list"] = time.monotonic() - started
        assert not MODEL_CHOICE.search(page.inner_text("body"))
        top = page.locator('[data-list="attention"] .title').all_inner_texts()
        assert top == ["Login fix", "Board lead"]  # asks for the owner, then running
        assert "Vraag: Apple or Google first?" in page.inner_text('[data-list="attention"]')
        page.screenshot(path=shots / "1-chats.png")

        # Every chat: the next page, an orchestrator filter, and search over all of them.
        page.click("[data-more]")
        page.locator("a.row", has_text="Chat number 60").wait_for()
        page.click('[data-view="orchestrators"]')
        page.locator('a.row:has-text("Board lead")').wait_for()
        page.click('[data-view="all"]')
        page.fill("input[name=q]", "search rewrite")
        page.locator('a.row:has-text("Search rewrite")').wait_for()
        page.screenshot(path=shots / "2-search.png")

        # An old chat: its history is fetched from the host on opening.
        started = time.monotonic()
        page.click('a.row:has-text("Search rewrite")')
        page.locator("text=Geschiedenis ophalen").wait_for()
        assert b.deliver_once(wait=0) == 1
        b.tick()
        page.locator(".msg.agent", has_text="History from long ago").wait_for()
        timings["old chat"] = time.monotonic() - started
        assert "claude-sonnet-5-5" in page.inner_text("header")  # its own model, shown only

        # A week-silent chat asks once before sending; then the message reaches the host.
        page.fill("textarea[name=text]", "Still relevant?")
        page.click(".composer button")
        page.locator(".msg.pending", has_text="In de wachtrij").wait_for()
        assert dialogs and "40 dagen stil" in dialogs[0]
        assert b.deliver_once(wait=0) == 1
        page.locator(".msg.pending", has_text="Afgeleverd").wait_for()
        assert host.sent == [("old", "Still relevant?")]
        page.screenshot(path=shots / "3-old-chat.png")

        # A recent chat sends at once: three taps from the list (open, type, send).
        page.click("a.back")
        page.fill("input[name=q]", "")
        page.locator('[data-list="attention"] a.row:has-text("Login fix")').click()
        page.fill("textarea[name=text]", "Google first")
        page.click(".composer button")
        assert b.deliver_once(wait=0) == 1
        assert host.sent[-1] == ("ask", "Google first")
        assert len(dialogs) == 1
        page.locator(".msg.pending", has_text="Afgeleverd").wait_for()
        page.click("[data-pin]")
        page.locator('[data-pin][aria-pressed="true"]').wait_for()

        # A Claude Code session outside T3: read only, with a way on to T3.
        page.goto(base + "/app/#/chat/" + "mac%2Fcc")
        page.locator(".msg.agent", has_text="Done.").wait_for()
        assert page.locator("textarea").count() == 0
        assert page.locator("text=Verder in T3").count() == 1
        page.screenshot(path=shots / "4-read-only.png")

        page.goto(base + "/app/#/instellingen")
        page.locator("text=Computers").wait_for()
        assert "Mac" in page.inner_text(".hosts")
        page.screenshot(path=shots / "5-settings.png")
        assert not MODEL_CHOICE.search(page.inner_text("body"))
        assert errors == []
        browser.close()
    print("timings", {k: round(v, 2) for k, v in timings.items()})
