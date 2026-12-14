"""In-process wake-ups for live readers: one condition per workspace.

The gateway is one process, so a publish wakes every SSE stream and outbox long-poll of that
workspace at once. Readers re-read the store after a wake; a wake carries no data.
"""

from __future__ import annotations

import threading

_lock = threading.Lock()
_conditions: dict = {}
_generations: dict = {}


def _condition(workspace_id: str) -> threading.Condition:
    with _lock:
        cond = _conditions.get(workspace_id)
        if cond is None:
            cond = _conditions[workspace_id] = threading.Condition()
            _generations[workspace_id] = 0
        return cond


def generation(workspace_id: str) -> int:
    cond = _condition(workspace_id)
    with cond:
        return _generations[workspace_id]


def notify(workspace_id: str) -> None:
    cond = _condition(workspace_id)
    with cond:
        _generations[workspace_id] += 1
        cond.notify_all()


def wait(workspace_id: str, seen: int, timeout: float) -> int:
    """Block until the generation passes ``seen`` or ``timeout`` ends. Returns the generation."""
    cond = _condition(workspace_id)
    with cond:
        cond.wait_for(lambda: _generations[workspace_id] != seen, timeout=timeout)
        return _generations[workspace_id]
