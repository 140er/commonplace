"""Settings deadlines and recovery use production JavaScript with a fake clock."""

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from commonplace.projects import routes

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = [
    "/api/connections",
    "/api/webhooks",
    "/api/plan",
    "/api/phone-push",
    "/api/chat-settings",
    "/api/settings/orchestration",
    "/api/settings/models",
]
SHARED = ["/api/boards?view=shell"]


@pytest.mark.parametrize("enabled", [False, True])
def test_orchestration_settings_lock_contention_is_retryable(monkeypatch, enabled):
    """A fake contended lock avoids sleeps and deadlocking the pinned code."""

    class ContendedLock:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def acquire(self, *, timeout):
            assert 0 < timeout <= 1
            return False

        def release(self):
            pytest.fail("A lock not acquired must not be released")

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE orchestration_settings(workspace_id TEXT, enabled INT)")
    conn.execute("INSERT INTO orchestration_settings VALUES ('workspace', ?)", (enabled,))
    gateway = SimpleNamespace(db=SimpleNamespace(_lock=ContendedLock(), _conn=conn))
    monkeypatch.setattr(routes, "_person", lambda *_: SimpleNamespace(workspace_id="workspace"))
    replies = []
    monkeypatch.setattr(
        routes, "send_json", lambda _, status, payload: replies.append((status, payload))
    )
    try:
        routes.orchestration_route(gateway, SimpleNamespace(command="GET"))
    finally:
        conn.close()
    assert replies == [(503, {"error": "settings_unavailable"})]
