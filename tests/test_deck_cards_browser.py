"""Deck cards in a real browser: what is drawn on the progress fields and marks of a card's Runs, not only their attributes."""

import json
import mimetypes
import shutil
from pathlib import Path
from urllib.parse import urlsplit

import pytest

STATIC = Path(__file__).resolve().parents[1] / "commonplace/web/static"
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
JOB = {
    "machine_label": "Studio",
    "thread_id": None,
    "outcome_code": None,
    "updated_at": "2026-11-11T10:00:00Z",
    "run": None,
}
JOBS = [
    {**JOB, "job": "job_q", "state": "queued"},
    {**JOB, "job": "job_l", "state": "leased"},
    {**JOB, "job": "job_s", "state": "starting"},
    {**JOB, "job": "job_u", "state": "uncertain"},
    {**JOB, "job": "job_x", "state": "starting", "unreachable": "worker_unavailable"},
    {**JOB, "job": "job_n", "state": "queued", "unreachable": "no_machine"},
    {
        **JOB,
        "job": "job_b",
        "state": "started",
        "unreachable": "binding_not_attested",
        "run": {"status": "started", "started_at": "2026-11-11T09:58:00Z", "ended_at": None},
    },
    {
        **JOB,
        "job": "job_e",
        # A run going on the same card, so this finished one is a strip behind it.
        "with": {
            **JOB,
            "job": "job_w",
            "state": "started",
            "run": {"status": "started", "started_at": "2026-11-11T09:59:00Z", "ended_at": None},
        },
        "state": "started",
        "thread_id": "thread-9",
        "run": {
            "status": "errored",
            "started_at": "2026-11-11T09:55:00Z",
            "ended_at": "2026-11-11T09:58:41Z",
            "cost_micros": 320000,
            "currency": "USD",
        },
    },
    {
        **JOB,
        "job": "job_r",
        "state": "started",
        "thread_id": "thread-1",
        "run": {"status": "started", "started_at": "2026-11-11T09:58:00Z", "ended_at": None},
    },
]


def mount(page, motion):
    html = "<!doctype html><html data-ui='deck'><meta name='viewport' content='width=device-width,initial-scale=1'>"
    html += "".join(f'<link rel="stylesheet" href="/app/{name}.css">' for name in STYLES)
    html += """<body><div id="root" style="max-width:480px;width:100%;box-sizing:border-box;padding:16px"></div><script type="module">
      import { cardRunsHTML, liveJobs } from '/app/cardruns.js';
      import { startFields } from '/app/deck-cards.js';
      const root = document.querySelector('#root');
      const jobs = JOBS;
      // One section per job, so each field is read on its own; the started run counts as being worked on.
      root.innerHTML = jobs.map(job => `<section class="card-runs" data-job="${job.job}">${cardRunsHTML(job.with ? [job, job.with] : [job], '', job.unreachable ? { configured: true, refusal: job.unreachable } : null, true, true)}</section>`).join('');
      startFields(root);
      await document.fonts.ready;
      window.ready = true;
    </script></body></html>""".replace("JOBS", json.dumps(JOBS))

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
    page.goto("http://example.test/")
    page.wait_for_function("window.ready === true")


# Per section: how many dots are lit (alpha well above the unlit grid) and what the mark animates.
DRAWN = """() => [...document.querySelectorAll('[data-job]')].filter(section => section.querySelector('.dk-field canvas')).map(section => {
  const canvas = section.querySelector('.dk-field canvas');
  const data = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
  let lit = 0, dim = 0; for (let i = 3; i < data.length; i += 4) { if (data[i] > 80) lit++; else if (data[i] > 30) dim++; }
  const mark = section.querySelector('.dk-card .dk-mark');
  return { job: section.dataset.job, lit, dim, size: canvas.width * canvas.height, markState: mark.dataset.state,
    pulse: [...mark.querySelectorAll('*')].map(el => getComputedStyle(el).animationName).find(name => name !== 'none') || 'none', live: section.querySelector('.dk-field').dataset.live };
})"""


# The marks of every live card: which mark it wears, whether it animates, and whether it carries a field at all.
MARKS = """() => [...document.querySelectorAll('[data-job]')].map(section => {
  const mark = section.querySelector('.dk-card .dk-mark');
  return mark ? { job: section.dataset.job, markState: mark.dataset.state, field: !!section.querySelector('.dk-field'),
    pulse: [...mark.querySelectorAll('*')].map(el => getComputedStyle(el).animationName).find(name => name !== 'none') || 'none' } : null;
}).filter(Boolean)"""


@pytest.fixture(scope="module")
def pw():
    sync = pytest.importorskip("playwright.sync_api")
    if not shutil.which("google-chrome"):
        pytest.skip("no Chrome")
    with sync.sync_playwright() as playwright:
        yield playwright


@pytest.mark.parametrize("motion", ["no-preference", "reduce"])
def test_only_a_started_run_has_a_field_and_no_mark_pulses(pw, motion):
    browser = pw.chromium.launch(executable_path=shutil.which("google-chrome"))
    page = browser.new_page(viewport={"width": 600, "height": 900}, reduced_motion=motion)
    try:
        mount(page, motion)
        marks = {row["job"]: row for row in page.evaluate(MARKS)}
        expected = {
            "job_q": "queued",
            "job_l": "leased",
            "job_s": "starting",
            "job_u": "unclear",
            "job_n": "queued",  # queued on an unreachable machine stays queued
            "job_x": "unclear",
            "job_b": "unclear",
        }
        for name, state in expected.items():
            # The header time and the log line say it: a waiting or unclear run has no empty field, and its mark holds still.
            assert marks[name]["markState"] == state and marks[name]["pulse"] == "none", marks[name]
            assert marks[name]["field"] is False, marks[name]
        for name in (
            "job_r",
            "job_e",
        ):  # job_e's section also holds a running run above its failed strip
            assert marks[name]["markState"] == "running" and marks[name]["field"] is True, marks[
                name
            ]
            assert marks[name]["pulse"] == "none", marks[
                name
            ]  # one motion per card: the field sweeps, the mark is a still dot
        rows = {row["job"]: row for row in page.evaluate(DRAWN)}
        running = rows["job_r"]
        # Moving, the band lights dots; under reduced motion the field rests as an even row of faint dots, with no band.
        assert (running["lit"] == 0) == (motion == "reduce"), running
        assert running["dim"] > 0, running  # at rest the dots show under reduced motion too
    finally:
        browser.close()


def test_a_running_field_changes_between_frames(pw):
    browser = pw.chromium.launch(executable_path=shutil.which("google-chrome"))
    page = browser.new_page(viewport={"width": 600, "height": 900})
    try:
        mount(page, "no-preference")
        first, second = page.evaluate(
            """async () => {
              const read = () => [...document.querySelectorAll('.dk-field canvas')].map(c => c.getContext('2d').getImageData(0, 0, c.width, c.height).data.join(','));
              const before = read();
              for (let i = 0; i < 30; i++) await new Promise(done => requestAnimationFrame(done));
              return [before, read()];
            }"""
        )
        changed = [a != b for a, b in zip(first, second)]
        assert changed == [True, True], (
            changed
        )  # only the two running cards carry a field, and both sweep
    finally:
        browser.close()


def test_a_phone_keeps_the_title_of_a_failed_run_strip_and_moves_its_numbers_to_a_line(pw):
    browser = pw.chromium.launch(executable_path=shutil.which("google-chrome"))
    page = browser.new_page(viewport={"width": 390, "height": 844})
    try:
        mount(page, "no-preference")
        shown = page.evaluate(
            """() => { const strip = document.querySelector('[data-job="job_e"] .dk-strip');
              const display = selector => getComputedStyle(strip.querySelector(selector)).display;
              const title = strip.querySelector('h4');
              return { clipped: title.scrollWidth > title.clientWidth, title: title.textContent, ran: display('.dk-ran'), cost: display('.dk-cost'),
                phone: display('.dk-phone'), phoneText: strip.querySelector('.dk-phone').textContent,
                time: strip.querySelector('.dk-time').getBoundingClientRect().right - strip.getBoundingClientRect().right };
            }"""
        )
        assert shown["title"] == "Ended with an error" and not shown["clipped"], shown
        assert shown["ran"] == "none" and shown["cost"] == "none" and shown["phone"] == "block", (
            shown
        )
        assert shown["phoneText"] == "ran 3m 41s · 0.32 USD", shown
        assert -40 <= shown["time"] <= 0, (
            shown
        )  # the age sits at the right edge, before the chevron
    finally:
        browser.close()


def test_a_wide_screen_keeps_the_run_time_and_cost_in_the_header_and_hides_the_phone_line(pw):
    browser = pw.chromium.launch(executable_path=shutil.which("google-chrome"))
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    try:
        mount(page, "no-preference")
        shown = page.evaluate(
            """() => { const strip = document.querySelector('[data-job="job_e"] .dk-strip');
              const display = selector => getComputedStyle(strip.querySelector(selector)).display;
              return { ran: display('.dk-ran'), cost: display('.dk-cost'), phone: display('.dk-phone') }; }"""
        )
        assert shown["phone"] == "none" and shown["ran"] != "none" and shown["cost"] != "none", (
            shown
        )
    finally:
        browser.close()
