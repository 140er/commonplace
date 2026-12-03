"""Optional real-shell Board/drawer interactions and responsive layout proof."""

import json
import mimetypes
import os
import shutil
from pathlib import Path
from urllib.parse import urlsplit

import pytest

STATIC = Path(__file__).resolve().parents[1] / "commonplace/web/static"
BOARD = {"slug": "product", "name": "Product", "cards": 6, "wing": "product"}
BOT = {"id": "shipping", "name": "Shipping", "board": "product", "kind": "project"}
CARD = {
    "number": 1,
    "version": 3,
    "board": "product",
    "status": "review",
    "need": "you",
    "title": "Ship consent for the phone feed",
    "body": "Ask before reading activity. The change is ready for your decision.",
    "assignee": "conn:worker",
    "ask": "Ship this change?",
    "ask_to": "user:owner",
    "ask_options": ["Approve", "Hold"],
    "events": [{"kind": "pr"}, {"kind": "approve"}],
    "head_sha": "abc1234",
    "checks": "pass",
    "updated_at": "2026-01-01T12:00:00Z",
}
CARDS = [
    CARD,
    {
        **CARD,
        "number": 2,
        "title": "Agree the action list",
        "status": "todo",
        "assignee": "conn:reserved",
        "ask": None,
        "need": "idle",
    },
    {
        **CARD,
        "number": 3,
        "title": "Share access per person",
        "status": "doing",
        "need": "working",
        "ask": None,
    },
    {**CARD, "number": 4, "title": "Check the import flow", "need": "idle", "ask": None},
    {
        **CARD,
        "number": 5,
        "title": "Import memory files",
        "status": "done",
        "need": "done",
        "ask": None,
    },
]


@pytest.fixture
def browser():
    if os.environ.get("COMMONPLACE_BROWSER_TESTS") == "off":
        pytest.skip("optional browser checks disabled")
    playwright = pytest.importorskip("playwright.sync_api", reason="optional browser dependency")
    with playwright.sync_playwright() as manager:
        try:
            instance = manager.chromium.launch(executable_path=shutil.which("google-chrome"))
        except playwright.Error as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip("optional browser executable unavailable")
            raise
        yield instance
        instance.close()


def open_board(page, *, look="deck", cards=CARDS, origin=None):
    responses = {
        "/api/me": {
            "actor": "user:owner",
            "name": "Owner",
            "workspace": "demo",
            "can_admin": True,
            "people": {"conn:worker": "Release coworker"},
            "role": "owner",
        },
        "/api/boards": {"boards": [BOARD]},
        "/api/boards/product/cards": {"cards": cards, "children": [], "linked": []},
        "/api/chat/product": {"board": "product", "messages": [origin] if origin else []},
        "/api/needs-me": {"count": 1},
        "/api/bots": {"bots": [BOT]},
        "/api/rules/count": {"waiting": 0},
        "/api/events": {"events": [], "seq": 0, "epoch": "fixture"},
    }
    writes = []

    def serve(route):
        path = urlsplit(route.request.url).path
        if path.startswith("/api/"):
            if route.request.method not in ("GET", "HEAD"):
                writes.append((path, route.request.post_data_json))
            data = responses.get(path, {})
            if path.startswith("/api/cards/") and path.rsplit("/", 1)[-1].isdigit():
                data = next(
                    card for card in cards if str(card["number"]) == path.rsplit("/", 1)[-1]
                )
            route.fulfill(body=json.dumps(data), content_type="application/json")
        else:
            file = STATIC / (path.removeprefix("/app/") or "index.html")
            if file.is_file():
                route.fulfill(
                    body=file.read_bytes(),
                    content_type=mimetypes.guess_type(file.name)[0] or "application/octet-stream",
                )
            else:
                route.fulfill(status=404, body="")

    page.route("**/*", serve)
    page.goto(f"http://example.test/app/?ui={look}#/board/product")
    page.wait_for_selector('.card[data-card="1"]')
    page.evaluate("document.fonts.ready")
    return writes


@pytest.mark.parametrize("size", [(1440, 900), (390, 844)], ids=["desktop", "phone"])
def test_board_drawer_and_existing_controls(browser, size, tmp_path):
    page = browser.new_page(
        viewport={"width": size[0], "height": size[1]},
        device_scale_factor=2,
        reduced_motion="reduce",
    )
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        writes = open_board(page)
        assert page.locator(".deck-board .col").count() == 4
        assert page.locator(".deck-board .col .n").count() == 4
        assert page.locator(".card.is-you").count() == 1
        for card in page.locator(".deck-board .card").all():
            css = card.evaluate(
                "el=>{const s=getComputedStyle(el);return [s.backgroundColor,s.borderLeftWidth,s.borderLeftColor]}"
            )
            assert css[0] == "rgb(28, 37, 48)"
            assert (css[1] == "2px") == (card.get_attribute("data-card") == "1")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if size[0] == 390:
            geometry = page.locator(".deck-board .board").evaluate(
                "el=>({x:el.getBoundingClientRect().x,width:el.clientWidth,scroll:el.scrollWidth})"
            )
            assert geometry["x"] == 16 and geometry["width"] == 358
            assert geometry["scroll"] > geometry["width"]
            pills = page.locator(".deck-board-states")
            pill_box = pills.bounding_box()
            actions = page.locator(".deck-board-phone-actions").bounding_box()
            assert pill_box["x"] == 16 and pill_box["width"] == 358
            review = pills.locator('[data-board-column="review"]').bounding_box()
            assert review["x"] + review["width"] <= pill_box["x"] + pill_box["width"] - 16
            assert pill_box["y"] >= actions["y"] + actions["height"]
            # The phone header names the page, so the page heading is not drawn and the actions row
            # sits at the right edge of the content.
            assert not page.locator(".deck-board-heading h1").is_visible()
            assert abs(actions["x"] + actions["width"] - (pill_box["x"] + pill_box["width"])) < 1
            # The few states wrap instead of scrolling, so none hides past the edge and no fade is drawn.
            assert pills.evaluate("el=>getComputedStyle(el).maskImage") == "none"
            for pill in pills.locator("button").all():
                box = pill.bounding_box()
                assert box["x"] >= pill_box["x"]
                assert box["x"] + box["width"] <= pill_box["x"] + pill_box["width"]
            # The phone header carries the More menu button and the page title.
            assert page.locator("#phone-bar .deck-phone-avatar").is_visible()
            assert page.locator("#phone-bar b").inner_text().strip() != ""
            assert page.locator("#col-todo").bounding_box()["width"] == 358
            page.locator('[data-board-column="done"]').click()
            page.wait_for_function(
                "document.querySelector('[data-board-column=done]').ariaPressed === 'true'"
            )
            assert abs(page.locator("#col-done").bounding_box()["x"] - 16) < 1
            page.locator('[data-board-column="todo"]').click()
        shots = Path(os.environ.get("CAPY_D_SHOTS", str(tmp_path)))
        shots.mkdir(parents=True, exist_ok=True)
        suffix = "phone" if size[0] == 390 else "desktop"
        assert page.locator(".deck-board-heading h1").inner_text() == "Board"
        if size[0] == 1440:
            # The four columns are right below, so the status chips are phone-only.
            assert not page.locator(".deck-board-filters").is_visible()
            page.locator(".board-tools .deck-board-menu summary").click()
            assert page.locator('.board-tools [data-action="coordinator"]').is_visible()
            assert page.locator('.board-tools [data-board-filter="mine"]').is_visible()
            page.locator(".board-tools .deck-board-menu summary").click()
        page.screenshot(path=str(shots / f"board-{suffix}.png"))
        page.locator('.card[data-card="1"] h3').click()
        page.wait_for_selector(".deck-card-drawer")
        drawer = page.locator("#card-panel")
        assert drawer.get_attribute("role") == "dialog"
        for text in ["Summary", "Bot", "Assigned to", "Version", "Progress"]:
            assert drawer.get_by_text(text, exact=True).count() >= 1
        assert drawer.locator(".deck-card-facts code").inner_text() == "abc1234"
        assert (
            drawer.locator(".deck-card-actions")
            .get_by_role("button", name="Approve", exact=True)
            .is_visible()
        )
        assert (
            drawer.locator(".deck-card-actions")
            .get_by_role("button", name="Hold", exact=True)
            .is_visible()
        )
        if size[0] == 390:
            box = drawer.bounding_box()
            assert box == {"x": 0, "y": 0, "width": 390, "height": 844}
            for control in drawer.locator("button, a, input, select, textarea").all():
                if control.is_visible():
                    assert control.bounding_box()["height"] >= 44
        else:
            assert drawer.evaluate("el=>getComputedStyle(el).borderRadius") == "12px"
        assert not drawer.locator('[data-form="comment"]').is_visible()
        assert drawer.locator(".ctx-body > [data-details-description]").is_visible()
        assert drawer.locator(".ctx-body > section:has(> .activity)").is_visible()
        for marker in [
            "[data-details-description]",
            ".activity",
            "[data-card-runs]",
            "[data-context-text]",
        ]:
            assert drawer.locator(f".deck-card-controls {marker}").count() == 0
        assert drawer.get_by_role("button", name="Close card").is_visible()
        assert drawer.locator(".deck-card-progress .child").count() == 3
        assert drawer.locator(".deck-card-progress .current .deck-board-dot").count() == 0
        assert drawer.locator(".deck-card-progress span.waiting").inner_text() == "Needs you"
        if size[0] == 390:
            label = drawer.locator(".deck-card-facts dt").first.bounding_box()
            value = drawer.locator(".deck-card-facts dd").first.bounding_box()
            assert abs(label["y"] + label["height"] / 2 - value["y"] - value["height"] / 2) < 1
        page.screenshot(path=str(shots / f"drawer-{suffix}.png"))
        drawer.get_by_role("button", name="Reply", exact=True).click()
        assert drawer.locator('[data-form="comment"]').is_visible()
        assert drawer.locator("textarea").evaluate("el => getComputedStyle(el).resize") == "none"
        drawer.locator("#details-comment").fill("Keep this draft")
        drawer.get_by_role("tab", name="Memory", exact=True).click()
        drawer.get_by_role("tab", name="Details", exact=True).click()
        assert drawer.locator("#details-comment").input_value() == "Keep this draft"
        drawer.get_by_role("button", name="Reply", exact=True).click()
        assert not drawer.locator('[data-form="comment"]').is_visible()
        with page.expect_response(
            lambda response: (
                urlsplit(response.url).path == "/api/cards/1/decide"
                and response.request.method == "POST"
            )
        ):
            drawer.locator('.deck-card-actions [data-choice="Hold"]').click()
        assert ("/api/cards/1/decide", {"choice": "Hold", "then": "return", "version": 3}) in writes
        drawer.locator(".hide").click()
        page.locator('.card[data-card="2"] h3').click()
        page.wait_for_selector('.deck-card-drawer[data-card="2"]')
        drawer.locator(".deck-card-controls summary").click()
        removal = drawer.get_by_role("button", name="Drop reservation", exact=True)
        assert removal.is_visible()
        assert drawer.locator("#card-status").is_visible()
        assert drawer.get_by_role("button", name="Hand off", exact=True).is_visible()
        removal.click()
        page.wait_for_selector("form.assignment-removal")
        assert page.locator('form.assignment-removal [name="version"]').input_value() == "3"
        assert not errors, errors
    finally:
        page.close()


def test_drawer_literal_text_and_resting_sections(browser):
    text = "$& $` $' $$"
    card = {
        **CARD,
        "title": f"Title {text}",
        "summary": f"Summary {text}",
        "body": f"Body {text}",
        "coworker": {"name": f"Coworker {text}"},
        "message_id": 17,
        "waiting": {"text": "Waiting for a decision"},
        "blocked_by": [],
        "events": [{"kind": "ask", "options": ["Approve"], "context": f"Context {text}"}],
    }
    origin = {"id": 17, "board": "product", "actor": "user:owner", "text": f"Origin {text}"}
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    try:
        open_board(page, cards=[card], origin=origin)
        page.locator('.card[data-card="1"] h3').click()
        drawer = page.locator(".deck-card-drawer")
        assert drawer.locator("[data-details-title]").inner_text() == card["title"]
        assert drawer.locator(".deck-card-summary p").inner_text() == card["summary"]
        assert drawer.locator(".deck-card-facts dd").nth(1).inner_text() == card["coworker"]["name"]
        quote = drawer.locator("[data-origin-text]")
        quote.wait_for()
        assert quote.inner_text() == origin["text"]
        assert drawer.locator(".deck-card-controls").get_attribute("open") is None
        for marker in [
            "[data-details-description]",
            ".activity",
            "[data-details-waiting]",
            "[data-details-blockers]",
            "[data-card-runs]",
            "[data-context-text]",
            "[data-origin-text]",
        ]:
            section = drawer.locator(marker)
            assert section.count() == 1
            assert section.evaluate("el => !el.closest('.deck-card-controls')")
        assert drawer.locator("[data-details-description] .body-text").inner_text() == card["body"]
        assert drawer.locator("[data-context-text]").inner_text() == f"Context {text}"
    finally:
        page.close()


def test_building_card_state_word_takes_its_phase_colour_and_one_strip_moves(browser):
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    try:
        open_board(page)
        word = page.locator('.card[data-card="3"] [data-card-state]')
        assert word.inner_text() == "Building"
        assert word.evaluate("el => getComputedStyle(el).color") == "rgb(127, 178, 240)"
        idle = page.locator('.card[data-card="4"] [data-card-state]')
        assert idle.evaluate("el => getComputedStyle(el).color") != "rgb(127, 178, 240)"
        assert page.locator(".deck-board .card .dk-progress").count() == 1
        assert page.locator('.card[data-card="3"] .dk-field[data-live="true"]').count() == 1
        assert page.locator('.card[data-card="3"] .dk-field canvas').evaluate(
            "c => c.width > 0 && c.getContext('2d').getImageData(0, 0, c.width, c.height).data.some((v, i) => i % 4 === 3 && v > 0)"
        )
    finally:
        page.close()


FRAMES = """async frames => {
  const read = () => [...document.querySelectorAll('.deck-board .card .dk-field canvas')].map(c => c.getContext('2d').getImageData(0, 0, c.width, c.height).data.join(','));
  const first = read();
  for (let i = 0; i < frames; i++) await new Promise(done => requestAnimationFrame(done));
  return [first, read(), [...document.querySelectorAll('.deck-board .card .dk-field')].map(f => f.dataset.live), [...document.querySelectorAll('.deck-board .card .dk-field canvas')].map(c => c.width)];
}"""


def test_a_strip_goes_to_the_building_card_a_bot_works_on_not_to_the_first_in_the_list(browser):
    # Three Building cards: card 3 and 7 are held by a bot, card 6 (listed between them) by a person.
    cards = [
        *CARDS,
        {
            **CARD,
            "number": 6,
            "title": "Second builder",
            "status": "doing",
            "need": "working",
            "ask": None,
            "assignee": "user:owner",
        },
        {
            **CARD,
            "number": 7,
            "title": "Third builder",
            "status": "doing",
            "need": "working",
            "ask": None,
            "assignee": "conn:other",
        },
    ]
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    try:
        open_board(page, cards=cards)
        before, after, live, widths = page.evaluate(FRAMES, 30)
        assert live == ["true", "true"] and len(widths) == 2, live
        assert page.locator('.card[data-card="3"] .dk-progress').count() == 1
        assert page.locator('.card[data-card="7"] .dk-progress').count() == 1
        assert page.locator('.card[data-card="6"] .dk-progress').count() == 0, (
            "held by a person: no strip"
        )
        assert before[0] != after[0] and before[1] != after[1], "the strips move"
        assert after[0] != after[1], "and not in step with each other"
        for strip in after:
            assert any(int(v) > 0 for v in strip.split(",")[3::4]), "and they are drawn"
    finally:
        page.close()


def test_no_board_strip_moves_while_a_card_is_open(browser):
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    try:
        open_board(page)
        assert page.locator(".deck-board .card .dk-progress").count() == 1
        page.locator('.card[data-card="3"] h3').click()
        page.wait_for_selector(".deck-card-drawer")
        assert page.locator(".deck-board .card .dk-progress").count() == 0, (
            "the open card's Runs carry the motion"
        )
        assert page.locator(".deck-card-drawer .dk-progress").count() == 0
    finally:
        page.close()


def test_no_board_strip_moves_when_the_card_is_reached_by_a_hash_change(browser):
    # A card reached by navigating to its address (not by clicking it) must also stop the strips behind the drawer: the unchanged
    # rows are kept on a redraw, so the open drawer has to be part of what decides they are unchanged.
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    try:
        open_board(page)
        assert page.locator('.card[data-card="3"] .dk-progress').count() == 1
        page.evaluate("location.hash = '#/card/3'")
        page.wait_for_selector(".deck-card-drawer")
        page.wait_for_function(
            "document.querySelectorAll('.deck-board .card .dk-progress').length === 0"
        )
        # Closing the card brings the strip back.
        page.locator('.deck-card-drawer [data-action="close-panel"]').first.click()
        page.wait_for_function(
            "document.querySelectorAll('.deck-board .card .dk-progress').length === 1"
        )
    finally:
        page.close()


def test_a_bot_that_the_server_marks_idle_or_expired_gets_no_strip(browser):
    cards = [
        *CARDS,
        {
            **CARD,
            "number": 6,
            "title": "Quiet bot",
            "status": "doing",
            "need": "idle",
            "ask": None,
            "assignee": "conn:quiet",
        },
        {
            **CARD,
            "number": 7,
            "title": "Lapsed claim",
            "status": "doing",
            "need": "expired",
            "ask": None,
            "assignee": "conn:lapsed",
        },
    ]
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    try:
        open_board(page, cards=cards)
        assert page.locator('.card[data-card="3"] .dk-progress').count() == 1
        assert (
            page.locator(
                '.card[data-card="6"] .dk-progress, .card[data-card="7"] .dk-progress'
            ).count()
            == 0
        )
    finally:
        page.close()
