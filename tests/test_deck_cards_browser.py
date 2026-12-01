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
    {**JOB, "job": "job_x", "state": "starting", "unreachable": True},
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
    html += """<body><div id="root" style="width:480px;padding:16px"></div><script type="module">
      import { cardRunsHTML, liveJobs } from '/app/cardruns.js';
      import { startFields } from '/app/deck-cards.js';
      const root = document.querySelector('#root');
      const jobs = JOBS;
      // One section per job, so each field is read on its own; the started run counts as being worked on.
      root.innerHTML = jobs.map(job => `<section class="card-runs" data-job="${job.job}">${cardRunsHTML([job], '', job.unreachable ? { configured: true, refusal: 'worker_unavailable' } : null, true, true)}</section>`).join('');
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
DRAWN = """() => [...document.querySelectorAll('[data-job]')].map(section => {
  const canvas = section.querySelector('.dk-field canvas');
  const data = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
  let lit = 0, dim = 0; for (let i = 3; i < data.length; i += 4) { if (data[i] > 80) lit++; else if (data[i] > 30) dim++; }
  const mark = section.querySelector('.dk-card .dk-mark');
  return { job: section.dataset.job, lit, dim, size: canvas.width * canvas.height, markState: mark.dataset.state,
    pulse: [...mark.querySelectorAll('*')].map(el => getComputedStyle(el).animationName).find(name => name !== 'none') || 'none', live: section.querySelector('.dk-field').dataset.live };
})"""


@pytest.fixture(scope="module")
def pw():
    sync = pytest.importorskip("playwright.sync_api")
    if not shutil.which("google-chrome"):
        pytest.skip("no Chrome")
    with sync.sync_playwright() as playwright:
        yield playwright


@pytest.mark.parametrize("motion", ["no-preference", "reduce"])
def test_only_a_started_run_lights_its_field_and_pulses_its_mark(pw, motion):
    browser = pw.chromium.launch(executable_path=shutil.which("google-chrome"))
    page = browser.new_page(viewport={"width": 600, "height": 900}, reduced_motion=motion)
    try:
        mount(page, motion)
        rows = {row["job"]: row for row in page.evaluate(DRAWN)}
        for waiting in ("job_q", "job_l", "job_s", "job_u"):
            row = rows[waiting]
            assert row["size"] > 0
            assert row["lit"] == 0, row  # an empty field: nothing is lit, so it cannot read as done
            assert row["dim"] > 0, row  # but its grid of dots is visible, not an empty well
            assert (
                row["markState"] == ("unclear" if waiting == "job_u" else "queued")
                and row["pulse"] == "none"
            ), row
            assert row["live"] == "false", row
        # A machine that cannot be reached: the run is "not clear", drawn still and empty.
        lost = rows["job_x"]
        assert (
            lost["lit"] == 0
            and lost["markState"] == "unclear"
            and lost["live"] == "false"
            and lost["pulse"] == "none"
        ), lost
        running = rows["job_r"]
        # Moving, the band lights dots; under reduced motion the field rests as an even row of faint dots, with no band.
        assert (running["lit"] == 0) == (motion == "reduce"), running
        assert running["dim"] > 0, running  # at rest the dots show under reduced motion too
        assert running["markState"] == "running", running
        assert running["pulse"] == ("none" if motion == "reduce" else "dk-pulse"), running
        assert running["live"] == "true"
    finally:
        browser.close()


def test_a_live_field_changes_between_frames_and_a_waiting_one_does_not(pw):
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
        assert changed == [False, False, False, False, False, True], changed
    finally:
        browser.close()
