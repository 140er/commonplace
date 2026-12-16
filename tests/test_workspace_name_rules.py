"""The browser uses the authoritative name rule, including Unicode semantics."""

import uuid

import pytest

from mempalace.config import name_validation_rules
from tests.test_commonplace_invites import world  # noqa: F401
from tests.test_workspace_creation import create


def test_workspace_payload_uses_authoritative_rules(world):  # noqa: F811
    response = world.owner.browser.get("/api/workspaces")
    assert response.status == 200
    assert response.json()["name_rules"] == name_validation_rules()


@pytest.mark.parametrize("name", ["UX-TEST leave", "My team", "Anna's space"])
def test_valid_examples_keep_the_post_contract(world, monkeypatch, name):  # noqa: F811
    monkeypatch.setenv("COMMONPLACE_SIGNUP", "open")
    response = create(world, body={"name": name, "request_id": str(uuid.uuid4())})
    assert response.status == 201, response.text
    assert response.json()["workspace"]["name"] == name


@pytest.mark.parametrize("name", ["UX-TEST (leave)", "[Research]", "bad/..<script>x</script>"])
def test_server_remains_authoritative_for_invalid_names(world, monkeypatch, name):  # noqa: F811
    monkeypatch.setenv("COMMONPLACE_SIGNUP", "open")
    response = create(world, body={"name": name, "request_id": str(uuid.uuid4())})
    assert response.status == 400
    assert response.json()["error"] == (
        "Workspace name contains invalid path characters"
        if "/" in name
        else "Workspace name contains invalid characters"
    )
