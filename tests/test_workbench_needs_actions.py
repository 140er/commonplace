"""Needs me keeps every queued action reachable: direct plan review, Accept and stale-card recovery."""

from pathlib import Path

from tests._commonplace_helpers import hub_fixture  # noqa: F401
from tests.test_commonplace_board_authority import fresh as fresh
from tests.test_commonplace_boards import api

TESTS = Path(__file__).parent


def test_done_review_offers_accept(hub, fresh):
    # An explicit owner import stands in for a finished card that waits for the owner's review.
    card = fresh.owner.seed_card(
        board="work", title="Synthetic finished work", body="Done?", status="review"
    )
    code, report = api(hub, fresh.cookie, "GET", "/api/needs-me")
    assert code == 200, report
    item = next(c for c in report["done_review"] if c["number"] == card["number"])
    assert item["actions"] == ["accept", "answer"]
