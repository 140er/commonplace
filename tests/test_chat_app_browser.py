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
        page.locator(".msg.pending", has_text="Google first").wait_for()  # queued first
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


# Every visible text element: its colour, and the first opaque background behind it, after opacity.
CONTRAST_JS = """() => {
  const rgba = (s) => (s.match(/[\\d.]+/g) || []).map(Number);
  const out = [];
  for (const el of document.querySelectorAll('body *')) {
    const text = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
    const box = el.getBoundingClientRect();
    if (!text || !box.width || !box.height || box.bottom < 0 || box.top > innerHeight) continue;
    let alpha = 1, bg = null;
    for (let n = el; n; n = n.parentElement) {
      const style = getComputedStyle(n);
      alpha *= Number(style.opacity);
      const c = rgba(style.backgroundColor);
      if (!bg && c.length && (c[3] === undefined || c[3] > 0.5)) bg = c.slice(0, 3);
    }
    const style = getComputedStyle(el);
    out.push({ sel: el.tagName.toLowerCase() + '.' + [...el.classList].join('.'), text: el.textContent.trim().slice(0, 30),
      fg: rgba(style.color).slice(0, 3), alpha, bg: bg || [255, 255, 255],
      large: parseFloat(style.fontSize) >= 24 || (parseFloat(style.fontSize) >= 18.66 && Number(style.fontWeight) >= 700) });
  }
  return out;
}"""


def _luminance(rgb):
    c = [x / 255 for x in rgb]
    c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def low_contrast(page):
    """Text below WCAG AA (4.5:1, 3:1 for large text) on the current screen."""
    found = []
    for t in page.evaluate(CONTRAST_JS):
        fg = [f * t["alpha"] + b * (1 - t["alpha"]) for f, b in zip(t["fg"], t["bg"])]
        a, b = _luminance(fg), _luminance(t["bg"])
        ratio = (max(a, b) + 0.05) / (min(a, b) + 0.05)
        if ratio < (3 if t["large"] else 4.5):
            found.append(f"{t['sel']} {t['text']!r} {ratio:.2f}")
    return found


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_every_screen_in_light_and_dark(bots_hub, tmp_path, scheme):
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
    base = f"http://127.0.0.1:{h.hub.port}"
    bar = {"light": "#f6f7f9", "dark": "#0e1116"}
    with pw.sync_playwright() as manager:
        browser = manager.chromium.launch()
        context = browser.new_context(
            viewport={"width": 390, "height": 844}, is_mobile=True, color_scheme=scheme
        )
        page = context.new_page()
        page.set_default_timeout(15000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("dialog", lambda dialog: dialog.accept())
        bad = {}

        def screen(name):
            page.wait_for_timeout(150)
            assert page.evaluate("document.documentElement.dataset.theme") == scheme
            theme_color = page.evaluate(
                "[...document.querySelectorAll('meta[name=theme-color]')].map(m => m.content)"
            )
            assert set(theme_color) == {bar[scheme]}, theme_color
            page.screenshot(path=shots / f"{scheme}-{name}.png")
            bad[name] = low_contrast(page)

        # Signed out: the sign-in screen follows the device setting too.
        page.goto(base + "/app/")
        page.locator("form[data-email]").wait_for()
        screen("signin")

        session = h.owner["Cookie"].split("=", 1)[1]
        context.add_cookies([{"name": sessions.COOKIE, "value": session, "url": base}])
        page.goto(base + "/app/")
        page.locator('[data-list="attention"] a.row').first.wait_for()
        screen("chats")

        page.locator('a.row:has-text("Login fix")').click()
        page.locator(".msg.agent", has_text="Apple or Google").wait_for()
        page.fill("textarea[name=text]", "Google first")
        page.click(".composer button")
        page.locator(".msg.pending", has_text="In de wachtrij").wait_for()
        assert page.input_value("textarea[name=text]") == ""  # sent text leaves the composer
        screen("chat")

        page.goto(base + "/app/#/chat/mac%2Fcc")
        page.locator("text=Verder in T3").wait_for()
        screen("read-only")

        page.goto(base + "/app/#/instellingen")
        page.locator("[data-theme-set]").first.wait_for()
        assert page.locator('[data-theme-set="system"][aria-pressed="true"]').count() == 1
        screen("settings")

        # A choice by hand beats the device setting, on this device, after a reload.
        other = "light" if scheme == "dark" else "dark"
        page.click(f'[data-theme-set="{other}"]')
        page.reload()
        page.locator(f'[data-theme-set="{other}"][aria-pressed="true"]').wait_for()
        assert page.evaluate("document.documentElement.dataset.theme") == other
        assert (
            page.evaluate("document.querySelector('meta[name=theme-color]').content") == bar[other]
        )
        page.click('[data-theme-set="system"]')
        assert page.evaluate("document.documentElement.dataset.theme") == scheme
        assert page.evaluate("localStorage.getItem('cmmn.theme')") is None

        assert errors == []
        assert {k: v for k, v in bad.items() if v} == {}
        browser.close()


def _phone(manager, h, base):
    browser = manager.chromium.launch()
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True)
    session = h.owner["Cookie"].split("=", 1)[1]
    context.add_cookies([{"name": sessions.COOKIE, "value": session, "url": base}])
    page = context.new_page()
    page.set_default_timeout(15000)
    return browser, page


def _host(h, tmp_path):
    token = h.hub.token(
        "live-bridge:mac", profile="slim", scopes=["agents:publish"], trust="trusted"
    )
    host = FakeHost()
    b = bridge.Bridge(
        f"http://127.0.0.1:{h.hub.port}", token, "mac", "Mac", t3=host, state_dir=tmp_path
    )
    b.tick()
    return b


def test_the_composer_clears_even_when_the_stream_repaints_first(bots_hub, tmp_path):
    """The send answer is held back until the stream has repainted the chat (the message
    was claimed and delivered meanwhile): the text must still leave the composer."""
    pw = pytest.importorskip("playwright.sync_api")
    h = bots_hub
    b = _host(h, tmp_path)
    base = f"http://127.0.0.1:{h.hub.port}"
    with pw.sync_playwright() as manager:
        browser, page = _phone(manager, h, base)
        page.goto(base + "/app/#/chat/mac%2Fask")
        page.locator(".msg.agent", has_text="Apple or Google").wait_for()

        def slow_send(route):
            response = route.fetch()
            assert b.deliver_once(wait=0) == 1  # the stream now reports it delivered
            time.sleep(1.5)  # and the page repaints from the stream before this answer
            route.fulfill(response=response)

        page.route("**/api/live/send", slow_send)
        page.fill("textarea[name=text]", "Google first")
        page.click(".composer button")
        page.locator(".msg.pending", has_text="Afgeleverd").wait_for()
        page.wait_for_timeout(300)
        assert page.input_value("textarea[name=text]") == ""
        browser.close()


def test_a_late_list_answer_never_replaces_a_newer_search(bots_hub, tmp_path, monkeypatch):
    """Back to the list starts a reload of the whole list; the person searches before it
    answers. The search result stays, and so does the typed text."""
    pw = pytest.importorskip("playwright.sync_api")
    from commonplace.live import store as live_store

    h = bots_hub
    _host(h, tmp_path)
    base = f"http://127.0.0.1:{h.hub.port}"
    slow = {"on": False}
    real = live_store.LiveStore.list_threads

    def list_threads(self, **kw):
        if slow["on"] and not kw.get("q"):
            time.sleep(2)  # the whole list answers after the search (the server is threaded)
        return real(self, **kw)

    monkeypatch.setattr(live_store.LiveStore, "list_threads", list_threads)
    with pw.sync_playwright() as manager:
        browser, page = _phone(manager, h, base)
        page.goto(base + "/app/#/chat/mac%2Fask")
        page.locator(".msg.agent", has_text="Apple or Google").wait_for()
        slow["on"] = True
        page.click("a.back")
        page.locator("input[name=q]").fill("search rewrite")
        page.wait_for_timeout(3500)
        titles = page.locator("a.row .title").all_inner_texts()
        assert titles == ["Search rewrite"], titles[:3]
        assert page.input_value("input[name=q]") == "search rewrite"
        browser.close()
