"""Workspace bootstrap keeps the owner queue optional without granting authority."""

from commonplace import sessions
from tests._commonplace_helpers import hub_fixture  # noqa: F401
from tests.test_commonplace_boards import api


def test_member_cannot_read_owner_queue(hub):
    user = hub.db.create_user("member@example.test")
    hub.db.add_member(hub.workspace, user, "member", actor=hub.admin)
    session = sessions.redeem_login_link(
        hub.db,
        sessions.create_login_link(hub.db, "member@example.test", hub.workspace),
    )
    cookie = {"Cookie": f"{sessions.COOKIE}={session}"}
    assert api(hub, cookie, "GET", "/api/me")[1]["can_admin"] is False
    status, payload = api(hub, cookie, "GET", "/api/needs-me")
    assert status == 403
    assert "owner" in payload["error"]
    assert api(hub, cookie, "GET", "/api/boards")[0] == 200
