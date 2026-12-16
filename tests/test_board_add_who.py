"""#547: the Add card form's Who lists the board's agents, and the text says whether choosing one starts a run.

The list comes from the server for the signed-in person (the owner sees every agent that can work on the board, a
member only their own) and carries what handing a card to each agent does.
"""

from tests._phase_b_helpers import World, cap, seed
from tests._projects_helpers import projects_hub_fixture  # noqa: F401


def configured(projects_hub):
    w = World(projects_hub.hub)
    seed(w)
    cap(w, 1)
    w.configure(max_agents=1)
    worker = w.db.authenticate_connection(w.machine()["worker_connection_id"])
    return w, worker


def assignees(h, auth, board="acme"):
    status, body, _ = h.request(auth, "GET", f"/api/boards/{board}/assignees")
    return status, body


def test_owner_lists_the_agents_and_what_assigning_each_does(projects_hub):
    h = projects_hub
    w, worker = configured(h)
    status, body = assignees(h, h.owner)
    assert status == 200 and body["board"] == "acme"
    by_ref = {agent["ref"]: agent for agent in body["agents"]}
    # The board's Coworker worker is the only one a person's hand-over starts; every other agent is only given the card.
    assert by_ref[worker.actor]["starts_run"] is True
    assert by_ref[w.a.actor]["starts_run"] is False and by_ref[w.a.actor]["name"] == "orch-a"
    assert [ref for ref, agent in by_ref.items() if agent["starts_run"]] == [worker.actor]
    assert all(set(agent) == {"ref", "name", "starts_run"} for agent in body["agents"])


def test_the_list_is_for_people_on_a_board_they_can_see(projects_hub):
    h = projects_hub
    configured(h)
    assert assignees(h, h.owner, "missing")[0] == 404
    assert assignees(h, h.a1)[0] == 403
    assert assignees(h, None)[0] in (401, 403)
