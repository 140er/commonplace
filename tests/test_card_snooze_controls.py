"""Browser-free controls in both card drawers and boards."""

from commonplace.orch import durable
from commonplace.runner.jobs import JobStore
from tests._console_helpers import console_hub_fixture, service  # noqa: F401
from tests.test_card_snooze import fake_clock  # noqa: F401


def test_snoozed_proposal_leaves_needs_queue_and_wake_restores_it(console_hub):
    h = console_hub
    owner = service(h.hub, h.person(h.hub.admin))
    n = owner.task_add("Consider later", board="work", status="backlog")["number"]
    with owner.store.transaction() as conn:
        conn.execute("UPDATE tasks SET proposal_status='pending' WHERE id=?", (n,))

    def queued():
        return {c["number"] for c in h.get(h.owner, "/api/needs-me")[1]["backlog_from_agents"]}

    assert n in queued()
    assert h.post(h.owner, f"/api/card-snooze/{n}", {"until": "2030-01-08T09:00Z"})[0] == 200
    assert n not in queued()
    assert h.post(h.owner, f"/api/card-snooze/{n}/cancel", {})[0] == 200
    assert n in queued()


def test_existing_dispatch_list_uses_the_same_snooze_and_wake(console_hub):
    h = console_hub
    owner = service(h.hub, h.person(h.hub.admin))
    n = owner.task_add("Dispatch later", board="work")["number"]
    store = JobStore(h.hub.gateway, h.hub.workspace)
    with owner.store.connection() as conn:
        board = dict(conn.execute("SELECT * FROM boards WHERE slug='work'").fetchone())

    def offered():
        return {c["card"] for c in durable.unstarted_todo(owner.ctx, store, board)}

    assert n in offered()
    assert h.post(h.owner, f"/api/card-snooze/{n}", {"until": "2030-01-08T09:00Z"})[0] == 200
    assert n not in offered()
    assert h.post(h.owner, f"/api/card-snooze/{n}/cancel", {})[0] == 200
    assert n in offered()
