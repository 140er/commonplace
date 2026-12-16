"""Workbench follow-ups: CSP-safe styles, direct decision answers, palette focus, restricted flag."""

from pathlib import Path

from tests._commonplace_helpers import hub_fixture  # noqa: F401
from tests.test_commonplace_board_authority import fresh as fresh
from tests.test_commonplace_boards import api

TESTS = Path(__file__).parent
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self'; font-src 'self'; connect-src 'self'; "
    "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)


def test_card_payload_carries_restricted_flag(hub, fresh):
    parent = fresh.connect("parent")
    child = fresh.connect("child", parent=parent.id, trust="untrusted", write_wing="inbox")
    filed = child.work.task_add(board="work", title="Synthetic proposal", body="Synthetic body")
    own = fresh.owner.task_add(board="work", title="Synthetic owner card")
    status, restricted = api(hub, fresh.cookie, "GET", f"/api/cards/{filed['number']}")
    assert status == 200 and restricted.get("restricted") is True  # RED
    status, trusted = api(hub, fresh.cookie, "GET", f"/api/cards/{own['number']}")
    assert status == 200 and trusted.get("restricted") is False


def test_guard_csp_header_unchanged():
    from commonplace import web

    assert web.CSP == CSP

    class Handler:
        def __init__(self):
            self.headers = {}
            self.wfile = type("W", (), {"write": lambda self, data: None})()

        def send_response(self, status):
            self.status = status

        def send_header(self, name, value):
            self.headers[name] = value

        def end_headers(self):
            pass

    h = Handler()
    web._response(h, 200, b"<!doctype html>", "text/html; charset=utf-8")
    assert h.headers["Content-Security-Policy"] == CSP
