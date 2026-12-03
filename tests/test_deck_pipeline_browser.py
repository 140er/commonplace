"""The Pipeline view in a real browser over the example fixture: layout at desktop and phone size,
phone stacking, the empty state, reduced motion. Skips without Playwright or Chrome.
Set PIPELINE_SHOTS to a directory to also write screenshots."""

import json
import mimetypes
import os
import re
import shutil
from pathlib import Path
from urllib.parse import urlsplit

import pytest

STATIC = Path(__file__).resolve().parents[1] / "commonplace/web/static"
FIXTURE = json.loads(Path(__file__).with_name("pipeline_fixture.json").read_text())
STYLES = [
    "app",
    "screens",
    "map",
    "mix",
    "ui",
    "deck",
    "deck-capy",
    "deck-art",
    "deck-shell",
    "deck-cards",
]


def mount(page, answer, route="#/pipeline"):
    html = "<!doctype html><meta name='viewport' content='width=device-width,initial-scale=1'>"
    html += "".join(f'<link rel="stylesheet" href="/app/{name}.css">' for name in STYLES)
    html += """<div id="root"><div class="shell two" data-view="page"><main class="center">
        <div id="phone-bar"></div><header class="head"></header><div id="content"></div>
        <div id="phone-tabs"></div></main></div></div><script type="module">
        import { createDeck, applyDeck } from '/app/deck.js';
        applyDeck();
        window.answer = ANSWER;
        const api = async path => {
          if (path.startsWith('/api/pipeline/prs')) return window.answer;
          return {};
        };
        const ui = createDeck({root:document.querySelector('#root'),api,
          context:() => ({me:{workspace:'demo',actor:'demo',can_admin:true,role:'owner'},boards:[],needs:{},go(){}}),title(){}});
        window.ui = ui;
        await ui.show(ROUTE);
        await document.fonts.ready;
        window.ready = true;
        </script>""".replace("ANSWER", json.dumps(answer)).replace("ROUTE", json.dumps(route))

    def serve(request):
        path = urlsplit(request.request.url).path
        if path == "/":
            request.fulfill(body=html, content_type="text/html")
        else:
            file = STATIC / path.removeprefix("/app/")
            if file.is_file():
                request.fulfill(
                    body=file.read_bytes(),
                    content_type=mimetypes.guess_type(file.name)[0] or "application/octet-stream",
                )
            else:
                request.fulfill(status=404, body="")

    page.route("**/*", serve)
    page.goto("http://example.test/?ui=deck" + route)
    page.wait_for_function("window.ready === true")
    page.wait_for_function("document.querySelector('link[data-pipeline-style]')?.sheet")
    page.wait_for_selector(".pl-pr, .pl-empty", timeout=5000)


def open_steps(page):
    """The step blocks sit under "All steps and waits"; open them to measure the canvas."""
    page.evaluate("document.querySelectorAll('.pl-all').forEach(el => { el.open = true; })")


def browser_page(pw, width, height=900, **options):
    browser = pw.chromium.launch(executable_path=shutil.which("google-chrome"))
    return browser, browser.new_page(
        viewport={"width": width, "height": height}, device_scale_factor=2, **options
    )


def shot(page, name):
    folder = os.environ.get("PIPELINE_SHOTS")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(folder) / f"{name}.png"), full_page=True)


def boxes(page, selector):
    return page.evaluate(
        """selector => [...document.querySelectorAll(selector)].map(el => {
          const r = el.getBoundingClientRect(); return {left:r.left, right:r.right, top:r.top, bottom:r.bottom, width:r.width};
        })""",
        selector,
    )


@pytest.fixture(scope="module")
def pw():
    sync = pytest.importorskip("playwright.sync_api")
    if not shutil.which("google-chrome"):
        pytest.skip("no Chrome")
    with sync.sync_playwright() as playwright:
        yield playwright


def test_desktop_draws_connected_blocks_in_a_wrapping_canvas(pw):
    browser, page = browser_page(pw, 1280)
    try:
        mount(page, FIXTURE)
        open_steps(page)
        scroll = page.evaluate("document.documentElement.scrollWidth")
        assert scroll == 1280
        first = page.locator(".pl-pr").first
        cells = boxes(page, ".pl-pr:first-of-type .pl-cell")
        assert len(cells) == 11
        tops = sorted({round(c["top"]) for c in cells})
        assert 2 <= len(tops) <= 4, tops  # a few rows, left to right then down
        row = [c for c in cells if round(c["top"]) == tops[0]]
        assert [c["left"] for c in row] == sorted(c["left"] for c in row)
        wires = boxes(page, ".pl-pr:first-of-type .pl-wire")
        blocks = boxes(page, ".pl-pr:first-of-type .pl-block")
        for block, wire in zip(blocks, wires):
            if abs(block["top"] - wire["top"]) < 80 and wire["left"] > block["left"]:
                assert (
                    wire["left"] >= block["right"] - 0.5
                )  # the connector starts where its block ends
        assert first.locator("> summary").bounding_box()["height"] >= 44
        for pill in boxes(page, ".pl-wait"):
            assert pill["right"] - pill["left"] <= 76, pill
        shot(page, "desktop-1280")
    finally:
        browser.close()


def test_phone_stacks_every_block_and_connector_vertically(pw):
    browser, page = browser_page(pw, 390, 844)
    try:
        mount(page, FIXTURE)
        open_steps(page)
        assert page.evaluate("document.documentElement.scrollWidth") == 390
        blocks = boxes(page, ".pl-pr:first-of-type .pl-block")
        assert len(blocks) == 11
        assert len({round(b["left"]) for b in blocks}) == 1, "blocks share one column"
        assert all(b["right"] <= 390 - 8 for b in blocks)
        assert [b["top"] for b in blocks] == sorted(b["top"] for b in blocks)
        assert all(a["bottom"] <= b["top"] for a, b in zip(blocks, blocks[1:]))
        for wait in boxes(page, ".pl-pr:first-of-type .pl-wait"):
            assert wait["left"] >= 0 and wait["right"] <= 390, wait
        shot(page, "phone-390")
    finally:
        browser.close()


def test_empty_state_explains_where_data_comes_from(pw):
    browser, page = browser_page(pw, 390, 844)
    try:
        mount(page, {"demo": False, "prs": []})
        text = page.locator(".pl-empty").inner_text()
        assert "Pipeline events come from the deploy flow" in text
        assert page.locator(".pl-empty .cp-art svg").count() == 1
        assert page.evaluate("document.documentElement.scrollWidth") == 390
        shot(page, "empty-phone-390")
    finally:
        browser.close()


def test_reduced_motion_stops_the_pulse(pw):
    browser, page = browser_page(pw, 1280, reduced_motion="reduce")
    try:
        mount(page, FIXTURE)
        names = page.evaluate(
            """() => [...document.querySelectorAll('.pl-mark[data-state="running"] circle:last-child')]
              .map(el => getComputedStyle(el).animationName)"""
        )
        assert names and set(names) == {"none"}, names
    finally:
        browser.close()
    browser, page = browser_page(pw, 1280, reduced_motion="no-preference")
    try:
        mount(page, FIXTURE)
        names = page.evaluate(
            """() => [...document.querySelectorAll('.pl-mark[data-state="running"] circle:last-child')]
              .map(el => getComputedStyle(el).animationName)"""
        )
        assert set(names) == {"pl-pulse"}, names
    finally:
        browser.close()


def test_the_example_banner_and_pr_header_stats_fit_the_phone(pw):
    browser, page = browser_page(pw, 390, 844)
    try:
        mount(page, FIXTURE)
        for stat in boxes(page, ".pl-stat"):
            assert stat["left"] >= 0 and stat["right"] <= 390, stat
    finally:
        browser.close()


def failed_answer():
    answer = json.loads(json.dumps(FIXTURE))
    row = next(item for item in answer["prs"] if item["pr"] == 102)
    row["state"], row["current_step"] = "failed", "check"
    check = next(step for step in row["steps"] if step["step"] == "check")
    check.update(
        state="fail",
        running=False,
        end="2026-11-15T11:52:00.000Z",
        detail="Smoke test failed: /healthz answered 503",
    )
    return answer


def test_the_deck_leads_with_the_active_step_and_three_strips_behind_it(pw):
    browser, page = browser_page(pw, 1280)
    try:
        mount(page, FIXTURE)
        deck = page.locator(".pl-pr:first-of-type .pl-deck")
        assert deck.locator(".dk-card").count() == 1
        assert deck.locator(".dk-card h4").inner_text() == "Check"
        assert deck.locator(".dk-card .dk-log").inner_text().strip()
        fonts = page.evaluate("""() => { const log = document.querySelector('.pl-deck .dk-log'), head = document.querySelector('.pl-deck .dk-card h4');
          return [getComputedStyle(log).fontFamily, getComputedStyle(head).fontFamily]; }""")
        assert "monospace" in fonts[0] and "monospace" not in fonts[1], fonts
        layers = boxes(page, ".pl-pr:first-of-type .dk-layer")
        assert (
            len(layers) == 3
            and layers[0]["width"]
            < layers[-1]["width"]
            < boxes(page, ".pl-pr:first-of-type .dk-card")[0]["width"]
        )
        # The step older than the nearest three is not faded away: it waits in the "earlier steps" fold.
        assert page.locator(".pl-pr:first-of-type .dk-layer[data-fade]").count() == 0
        assert page.locator(".pl-pr:first-of-type .dk-earlier").count() == 1
        # Folded blocks stay reachable.
        assert page.locator(".pl-pr:first-of-type .pl-all").get_attribute("open") is None
        shot(page, "deck-1280")
    finally:
        browser.close()


def test_a_failed_step_turns_red_in_place_with_its_reason(pw):
    browser, page = browser_page(pw, 390, 844)
    try:
        mount(page, failed_answer())
        card = page.locator(".pl-pr:first-of-type .dk-card")
        assert card.get_attribute("data-state") == "fail"
        assert "Smoke test failed: /healthz answered 503" in card.locator(".dk-log").inner_text()
        assert page.locator("dialog[open], [role=dialog]").count() == 0
        red = page.evaluate(
            "getComputedStyle(document.querySelector('.pl-pr .dk-card')).borderTopColor"
        )
        channels = [float(part) for part in re.findall(r"[0-9.]+", red)[:3]]
        assert channels[0] > channels[1] and channels[0] > channels[2], red  # red leads
        assert page.evaluate("document.documentElement.scrollWidth") == 390
        for box in boxes(page, ".pl-pr:first-of-type .dk-layer, .pl-pr:first-of-type .dk-card"):
            assert box["left"] >= 0 and box["right"] <= 390, box
        shot(page, "deck-failed-390")
    finally:
        browser.close()


def test_the_summary_card_lists_every_step_on_the_phone(pw):
    browser, page = browser_page(pw, 390, 844)
    try:
        mount(page, FIXTURE)
        summary = page.locator(".dk-summary").first
        assert summary.locator(".dk-steps li").count() == 11
        assert summary.locator("h4").inner_text() == "Deployed"
        assert page.evaluate("document.documentElement.scrollWidth") == 390
        shot(page, "deck-summary-390")
    finally:
        browser.close()


def test_reduced_motion_draws_the_field_still(pw):
    for motion in ("reduce", "no-preference"):
        browser, page = browser_page(pw, 1280, reduced_motion=motion)
        try:
            mount(page, FIXTURE)
            names = page.evaluate(
                """() => [...document.querySelectorAll('.dk-mark[data-state="running"] circle:last-child')]
                  .map(el => getComputedStyle(el).animationName)"""
            )
            # One motion per card: the field sweeps (for the first of the two running pull requests only), the mark is a still dot.
            assert names and set(names) == {"none"}, (motion, names)
            live = page.evaluate(
                "[...document.querySelectorAll('.dk-field')].map(f => f.dataset.live)"
            )
            assert live == ["true", "false"], (
                motion,
                live,
            )
            painted = page.evaluate(
                """() => { const c = document.querySelector('.dk-field canvas'); if (!c || !c.width) return false;
                  const data = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
                  for (let i = 3; i < data.length; i += 4) if (data[i] > 0) return true; return false; }"""
            )
            assert painted, motion
        finally:
            browser.close()


CONTRAST = """() => {
  const pixel = css => { const c = document.createElement('canvas').getContext('2d'); c.fillStyle = css; c.fillRect(0, 0, 1, 1); return c.getImageData(0, 0, 1, 1).data; };
  const luminance = ([r, g, b]) => [r, g, b].map(v => { v /= 255; return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }).reduce((sum, v, i) => sum + v * [.2126, .7152, .0722][i], 0);
  const ratio = (a, b) => { const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p); return (x + .05) / (y + .05); };
  return [...document.querySelectorAll('.dk-layer .dk-strip')].flatMap(strip => {
    const layer = strip.closest('.dk-layer'), back = pixel(getComputedStyle(strip).backgroundColor);
    return [...strip.querySelectorAll('h4, .dk-time, .dk-range, .dk-note, .dk-detail')].map(el => ({ depth: layer.dataset.depth, text: el.textContent.trim(), ratio: ratio(pixel(getComputedStyle(el).color), back), opacity: Number(getComputedStyle(layer).opacity) }));
  });
}"""


def test_stacked_strips_keep_their_words_readable_at_every_depth(pw):
    for answer in (FIXTURE, failed_answer()):
        browser, page = browser_page(pw, 1280)
        try:
            mount(page, answer)
            rows = page.evaluate(CONTRAST)
            assert {row["depth"] for row in rows} >= {"1", "2", "3"}, rows
            for row in rows:
                if row["depth"] != "4":  # the fourth strip is faded out and hidden
                    assert row["ratio"] >= 4.5, row
                    assert row["opacity"] == 1, row
        finally:
            browser.close()


def test_a_finished_step_slides_into_the_stack_unless_motion_is_reduced(pw):
    front = ".pl-pr[data-pr='example/app#102'] .dk-front .dk-card"
    for motion, expected in (("no-preference", ["check"]), ("reduce", [])):
        browser, page = browser_page(pw, 1280, reduced_motion=motion)
        try:
            mount(page, FIXTURE)
            # Record what the page animates (no timing involved), then change the data and read again.
            page.evaluate(
                """() => {
                  window.slid = [];
                  const animate = Element.prototype.animate;
                  Element.prototype.animate = function (...args) { window.slid.push(this.dataset.step); return animate.apply(this, args); };
                  const next = JSON.parse(JSON.stringify(window.answer));
                  const row = next.prs.find(item => item.pr === 102), step = name => row.steps.find(item => item.step === name);
                  Object.assign(step('check'), { state: 'pass', running: false, end: '2026-11-15T11:50:00.000Z' });
                  Object.assign(step('merge'), { present: true, state: 'running', running: true, start: '2026-11-15T11:50:05.000Z', duration: 3 });
                  row.current_step = 'merge';
                  window.answer = next;
                  window.ui.show('#/pipeline');
                }"""
            )
            # The redraw and the slide happen in one step, so the new front card is the condition to wait for.
            page.wait_for_function(f"document.querySelector(\"{front}\")?.dataset.step === 'merge'")
            assert page.evaluate("window.slid") == expected, motion
        finally:
            browser.close()


def test_the_pipeline_header_keeps_a_two_by_two_grid_on_the_phone(pw):
    browser, page = browser_page(pw, 390, 844)
    try:
        mount(page, FIXTURE)
        tops = page.evaluate(
            "[...document.querySelectorAll('.pl-pr:first-of-type .pl-stat')].map(el => Math.round(el.getBoundingClientRect().top))"
        )
        assert len(tops) == 4 and tops[0] == tops[1] and tops[2] == tops[3] and tops[2] > tops[0], (
            tops
        )
    finally:
        browser.close()


def test_a_pull_request_waiting_on_its_next_step_shows_that_step_as_the_front_card(pw):
    answer = json.loads(json.dumps(FIXTURE))
    row = next(item for item in answer["prs"] if item["pr"] == 102)
    row["current_step"] = "merge"
    check = next(step for step in row["steps"] if step["step"] == "check")
    check.update(state="pass", running=False, end="2026-11-15T11:50:00.000Z")
    merge = next(step for step in row["steps"] if step["step"] == "merge")
    merge.update(
        present=False, state="pending", wait={"seconds": 600, "ongoing": True, "overlap": False}
    )
    browser, page = browser_page(pw, 390, 844)
    try:
        mount(page, answer)
        card = page.locator(".pl-pr:first-of-type .dk-front .dk-card")
        assert (
            card.get_attribute("data-step") == "merge"
            and card.get_attribute("data-state") == "pending"
        )
        assert "Waiting to start" in card.locator(".dk-log").inner_text()
        assert card.locator(".dk-field").count() == 0, (
            "no empty field for a step that has not started"
        )
        assert card.locator(".dk-time").inner_text().startswith("waiting 10m 00s")
        assert (
            page.locator(".pl-pr:first-of-type .dk-layer .dk-strip[data-step='check']").count() == 1
        )
        assert page.evaluate("document.documentElement.scrollWidth") == 390
        shot(page, "deck-waiting-390")
    finally:
        browser.close()


def test_the_earlier_steps_open_in_place_and_stay_open(pw):
    browser, page = browser_page(pw, 1280)
    try:
        mount(page, FIXTURE)
        fold = page.locator(".pl-pr:first-of-type .dk-earlier")
        assert fold.locator("summary").inner_text() == "1 earlier step"
        assert fold.get_attribute("open") is None
        assert page.locator(".pl-pr:first-of-type .dk-earlier-list .dk-strip").first.is_hidden()
        fold.locator("summary").click()
        assert fold.get_attribute("open") is not None
        strip = page.locator(".pl-pr:first-of-type .dk-earlier-list .dk-strip").first
        assert strip.is_visible() and strip.get_attribute("data-step") == "card"
        # The block grid stays folded under "All steps and waits".
        assert page.locator(".pl-pr:first-of-type .pl-all").get_attribute("open") is None
    finally:
        browser.close()


def test_an_opened_earlier_list_keeps_its_nodes_and_does_not_replay_its_open_animation_on_refresh(
    pw,
):
    list_css = ".pl-pr[data-pr='example/app#102'] .dk-earlier-list"
    browser, page = browser_page(pw, 1280)
    try:
        mount(page, FIXTURE)
        page.locator(".pl-pr[data-pr='example/app#102'] .dk-earlier summary").click()
        # Opening it is the one time the list animates: the animation runs, then ends.
        page.wait_for_function(
            "document.getAnimations().some(a => a.animationName === 'dk-open' && a.effect.target.closest('.dk-earlier-list'))"
        )
        page.wait_for_function(
            "!document.getAnimations().some(a => a.animationName === 'dk-open' && a.effect.target.closest('.dk-earlier-list'))"
        )
        page.evaluate(
            """css => {
              const list = document.querySelector(css);
              window.listNode = list; window.stripNode = list.querySelector('.dk-strip');
              window.before = list.textContent;
              const next = JSON.parse(JSON.stringify(window.answer));
              const row = next.prs.find(item => item.pr === 102);
              row.lead.seconds += 60; row.steps.find(step => step.step === 'card').duration += 60;
              window.answer = next;
              window.leadBefore = document.querySelector(".pl-pr[data-pr='example/app#102'] [data-stat=lead] b").textContent;
              window.ui.show('#/pipeline');
            }""",
            list_css,
        )
        page.wait_for_function(
            """() => document.querySelector(".pl-pr[data-pr='example/app#102'] [data-stat=lead] b").textContent !== window.leadBefore"""
        )
        kept = page.evaluate(
            """css => ({
              sameList: document.querySelector(css) === window.listNode,
              sameStrip: document.querySelector(css + ' .dk-strip') === window.stripNode,
              open: document.querySelector(css).closest('details').open,
              animating: document.getAnimations().some(a => a.animationName === 'dk-open' && a.effect.target.closest('.dk-earlier-list')),
              changed: document.querySelector(css).textContent !== window.before,
            })""",
            list_css,
        )
        assert kept == {
            "sameList": True,
            "sameStrip": True,
            "open": True,
            "animating": False,
            "changed": True,
        }, kept
    finally:
        browser.close()


def test_a_refresh_keeps_focus_and_the_strips_when_the_earlier_list_gains_a_step(pw):
    fold = ".pl-pr[data-pr='example/app#102'] .dk-earlier"
    browser, page = browser_page(pw, 1280)
    try:
        mount(page, FIXTURE)
        page.locator(fold + " summary").click()
        page.locator(fold + " summary").focus()
        page.evaluate(
            """fold => {
              window.cardStrip = document.querySelector(fold + " .dk-strip[data-step='card']");
              const next = JSON.parse(JSON.stringify(window.answer));
              const row = next.prs.find(item => item.pr === 102), step = name => row.steps.find(item => item.step === name);
              Object.assign(step('check'), { state: 'pass', running: false, end: '2026-11-15T11:50:00.000Z' });
              Object.assign(step('merge'), { present: true, state: 'running', running: true, start: '2026-11-15T11:50:05.000Z', duration: 3 });
              row.current_step = 'merge';
              window.answer = next;
              window.ui.show('#/pipeline');
            }""",
            fold,
        )
        page.wait_for_function(
            "document.querySelector(\".pl-pr[data-pr='example/app#102'] .dk-front .dk-card\")?.dataset.step === 'merge'"
        )
        kept = page.evaluate(
            """fold => ({
              steps: document.querySelectorAll(fold + ' .dk-strip').length,
              sameStrip: document.querySelector(fold + " .dk-strip[data-step='card']") === window.cardStrip,
              focusOnSummary: document.activeElement === document.querySelector(fold + ' summary'),
            })""",
            fold,
        )
        assert kept == {"steps": 2, "sameStrip": True, "focusOnSummary": True}, kept
    finally:
        browser.close()


def test_a_phone_puts_the_wait_on_the_strip_note_so_the_step_name_keeps_the_width(pw):
    browser, page = browser_page(pw, 390, 844)
    try:
        mount(page, FIXTURE)
        shown = page.evaluate(
            """() => ({
              wait: [...document.querySelectorAll('.pl-pr:first-of-type .dk-layer .dk-wait')].map(el => getComputedStyle(el).display),
              note: [...document.querySelectorAll('.pl-pr:first-of-type .dk-layer .dk-note')].map(el => getComputedStyle(el).display),
              range: document.querySelectorAll('.pl-pr:first-of-type .dk-layer .dk-range').length,
              clipped: [...document.querySelectorAll('.pl-pr:first-of-type .dk-layer[data-depth="1"] h4')].map(el => el.scrollWidth > el.clientWidth),
            })"""
        )
        assert shown["wait"] and set(shown["wait"]) == {"none"}, shown
        assert shown["note"] and set(shown["note"]) == {"block"}, shown
        assert shown["range"] == 0, shown  # the clock range stays in "All steps and waits"
        assert not any(shown["clipped"]), shown  # the nearest strip's name is not cut off
        assert page.evaluate("document.documentElement.scrollWidth") == 390
    finally:
        browser.close()


def test_a_wait_shows_only_where_it_differs_from_the_strip_ahead(pw):
    browser, page = browser_page(pw, 1280)
    try:
        mount(page, FIXTURE)
        waits = page.evaluate(
            "[...document.querySelectorAll('.pl-pr:first-of-type .dk-layer .dk-wait')].map(el => el.textContent)"
        )
        assert len(waits) == len(set(waits)), waits
    finally:
        browser.close()


def test_a_deployed_summary_names_the_step_after_ready(pw):
    browser, page = browser_page(pw, 390, 844)
    try:
        mount(page, FIXTURE)
        assert "after ready" in page.locator(".dk-summary").first.inner_text()
    finally:
        browser.close()


def test_strip_marks_wear_their_phase_colour(pw):
    browser, page = browser_page(pw, 1280)
    try:
        mount(page, FIXTURE)
        marks = page.evaluate(
            "[...document.querySelectorAll('.pl-pr:first-of-type .dk-strip[data-phase] .dk-mark')].map(el => getComputedStyle(el).color)"
        )
        assert len(marks) >= 3 and "rgb(134, 149, 166)" not in marks, marks  # not the neutral grey
    finally:
        browser.close()


def test_a_phone_lines_the_strip_durations_up_on_the_right(pw):
    browser, page = browser_page(pw, 390, 844)
    try:
        mount(page, FIXTURE)
        gaps = page.evaluate(
            """() => [...document.querySelectorAll('.pl-pr:first-of-type .dk-layer .dk-strip')].map(strip =>
              strip.getBoundingClientRect().right - strip.querySelector('.dk-time').getBoundingClientRect().right)"""
        )
        assert gaps and all(0 <= gap <= 20 for gap in gaps), gaps
        stat = page.evaluate(
            """() => { const b = document.querySelector('.pl-pr:first-of-type [data-stat="slowest"] b'); const span = b.querySelector('.pl-nowrap');
              return { whole: span.getClientRects().length } }"""
        )
        assert stat["whole"] == 1, stat  # the duration never breaks across lines
    finally:
        browser.close()
