"""Reservation removal uses the existing handoff, authority and audit path."""

import os
import shutil
from pathlib import Path

import pytest

from commonplace import sessions
from tests._commonplace_helpers import hub_fixture  # noqa: F401
from tests.test_commonplace_board_authority import fresh as fresh
from tests.test_commonplace_boards import api
from tests.test_commonplace_origin_holder_release import edit, snapshot
from tests.test_commonplace_stranded_reservations import reserved


def shown(locator):
    """Wait until the element is visible (a page may still be rendering); fails after Playwright's timeout."""
    from playwright.sync_api import expect

    expect(locator).to_be_visible()


def reservation(fresh, refusal=None):
    if refusal == "origin":
        _, receiver, number = reserved(fresh)
        # A historical reservation can remain Todo while origin release is pending.
        edit(fresh.owner, number, status="todo")
    else:
        creator = fresh.connect("creator")
        receiver = fresh.connect("receiver")
        number = creator.work.task_add(
            board="work", title="Prepare release notes", assignee=receiver.principal.actor
        )["number"]
    card = fresh.owner.task_show(number)
    assert card["status"] == "todo" and card["claim_until"] is None
    return card, receiver


def member_cookie(hub, fresh):
    email = "member@example.test"
    member = hub.db.create_user(email)
    hub.db.add_member(fresh.workspace, member, "member", actor=fresh.user)
    cookie = sessions.redeem_login_link(
        hub.db, sessions.create_login_link(hub.db, email, fresh.workspace)
    )
    return {"Cookie": f"{sessions.COOKIE}={cookie}"}


def test_removal_keeps_the_existing_handoff_audit(hub, fresh):
    card, receiver = reservation(fresh)
    number = card["number"]
    status, result = api(
        hub,
        fresh.cookie,
        "POST",
        f"/api/cards/{number}/handoff",
        {"to": "anyone", "note": "Available for the next person", "version": card["version"]},
    )
    assert status == 200, result
    assert result["status"] == "todo" and result["assignee"] is None
    assert result["claim_until"] is None
    event = fresh.owner.task_show(number)["events"][-1]
    assert event["kind"] == "handoff" and event["target"] is None
    assert event["text"] == "Available for the next person"
    assert event["actor"] == fresh.owner.principal.actor
    assert receiver.work.task_take_next(task=number)["status"] == "doing"


def test_reserved_card_names_its_holder_and_dropping_clears_it(hub, fresh):
    card, receiver = reservation(fresh)
    number = card["number"]
    # The owner and a member read the holder by name, never by the raw actor reference.
    for auth in (fresh.cookie, member_cookie(hub, fresh)):
        status, shown_card = api(hub, auth, "GET", f"/api/cards/{number}")
        assert status == 200, shown_card
        assert shown_card["reserved_for"] == "receiver"
        status, listing = api(hub, auth, "GET", "/api/boards/work/cards")
        assert status == 200, listing
        assert [c["reserved_for"] for c in listing["cards"] if c["number"] == number] == [
            "receiver"
        ]
    # Dropping from the card is the existing handoff route; the marker goes with the reservation.
    status, result = api(
        hub,
        fresh.cookie,
        "POST",
        f"/api/cards/{number}/handoff",
        {"to": "anyone", "note": "Reservation dropped", "version": card["version"]},
    )
    assert status == 200, result
    assert result["assignee"] is None and not result.get("reserved_for")
    assert fresh.owner.task_show(number)["events"][-1]["kind"] == "handoff"


def test_started_card_is_not_reserved(hub, fresh):
    card, receiver = reservation(fresh)
    receiver.work.task_take_next(task=card["number"])
    status, shown_card = api(hub, fresh.cookie, "GET", f"/api/cards/{card['number']}")
    assert status == 200 and shown_card["status"] == "doing"
    assert not shown_card.get("reserved_for")


@pytest.mark.parametrize("refusal", ["active", "non-owner", "origin", "blank"])
def test_removal_refusals_leave_card_and_audit_unchanged(hub, fresh, refusal):
    card, receiver = reservation(fresh, refusal)
    number = card["number"]
    auth = member_cookie(hub, fresh) if refusal == "non-owner" else fresh.cookie
    if refusal == "active":
        receiver.work.task_take_next(task=number)
    before = snapshot(fresh.owner, number)
    status, result = api(
        hub,
        auth,
        "POST",
        f"/api/cards/{number}/handoff",
        {
            "to": "anyone",
            "note": "" if refusal == "blank" else "Drop reservation",
            "version": card["version"],
        },
    )
    assert status == (409 if refusal == "active" else 403), result
    assert result["error"]
    assert snapshot(fresh.owner, number) == before


def test_other_connection_cannot_remove_reservation_but_owner_can(hub, fresh):
    card, _ = reservation(fresh)
    outsider = fresh.connect("other-worker")
    path = f"/api/cards/{card['number']}/handoff"
    payload = {"to": "anyone", "note": "Return to the pool", "version": card["version"]}
    before = snapshot(fresh.owner, card["number"])
    status, result = api(hub, outsider.token, "POST", path, payload)
    assert status == 403, result
    assert snapshot(fresh.owner, card["number"]) == before
    status, result = api(hub, fresh.cookie, "POST", path, payload)
    assert status == 200, result
    assert result["assignee"] is None and result["claim_until"] is None


@pytest.fixture(scope="module")
def browser():
    if os.environ.get("CP_BROWSER_E2E") == "0":
        pytest.skip("browser checks disabled")
    required = os.environ.get("CP_BROWSER_E2E") == "1"
    if required:
        from playwright import sync_api as playwright
    else:
        playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as manager:
        try:
            browser = manager.chromium.launch(executable_path=shutil.which("google-chrome"))
        except playwright.Error:
            if required:
                raise
            pytest.skip("browser executable is unavailable")
        yield browser
        browser.close()


def shot(page, look, state, width):
    folder = os.environ.get("ASSIGNMENT_SHOTS")
    if folder:
        target = Path(folder)
        target.mkdir(parents=True, exist_ok=True)
        page.screenshot(
            path=str(
                target / f"502-design-{look}-{state}-{'phone' if width == 390 else 'desktop'}.png"
            ),
            animations="disabled",
        )
