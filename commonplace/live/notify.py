"""Phone notifications for agent signals: a thread asks for the owner, or reports it is done.

Reuses the owner's opt-in phone subscription (``/api/phone-push``) and its ntfy server. Like
the card notifications, the text names no content: only what happened, and a link that opens
the chat (a short ``/s/`` link to the app path, no credential; opening it still needs sign-in).
One attempt per signal, on one background worker off the publishing request; a failed post is
logged, not retried (the signal stays on the chat list either way).
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from commonplace import urls

logger = logging.getLogger("commonplace.live")

BODIES = {"NEEDS-JEFFREY": "Een agent vraagt je iets", "DONE": "Een agent is klaar"}
# One worker for every notification of this process: a burst of signals waits its turn.
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="live-notify")
MAX_PENDING = 32  # more waiting than this (the push server is down): drop, the list still shows it
_pending = 0
_pending_lock = threading.Lock()


def chat_path(workspace_id: str, thread_id: str) -> str:
    return f"/app/?w={workspace_id}#/chat/{thread_id}"


def _topics(db, workspace_id) -> list:
    from commonplace.phone_push import eligibility, schema

    schema.ensure(db)
    with db._lock:
        rows = db._conn.execute(
            "SELECT user_id, topic FROM phone_push_subscriptions WHERE workspace_id=? AND active=1",
            (workspace_id,),
        ).fetchall()
    return [
        r["topic"]
        for r in rows
        if eligibility.owner_principal(db, r["user_id"], workspace_id) is not None
        and not eligibility.paused(db, r["user_id"], workspace_id)
    ]


def deliver(gateway, workspace_id: str, thread_id: str, signal: str) -> list:
    """Post one notification per active owner subscription. Returns the outcomes."""
    from commonplace.phone_push import config, sender

    body = BODIES.get(signal)
    settings = config.load()
    if body is None or settings is None or getattr(gateway, "phone_push", None) is None:
        return []
    topics = _topics(gateway.db, workspace_id)
    if not topics:
        return []
    click = urls.share_link(gateway.db, workspace_id, chat_path(workspace_id, thread_id))
    priority = "high" if signal == "NEEDS-JEFFREY" else "default"
    return [sender.post(settings, topic, body, priority=priority, click=click) for topic in topics]


def signal(gateway, workspace_id: str, thread_id: str, name: str):
    """Notify in the background; publishing never waits for the phone."""
    global _pending
    if name not in BODIES:
        return
    with _pending_lock:
        if _pending >= MAX_PENDING:
            logger.warning("live signal notification dropped: %d already waiting", _pending)
            return
        _pending += 1

    def run():
        try:
            for outcome in deliver(gateway, workspace_id, thread_id, name):
                if outcome[0] != "accepted":
                    logger.warning("live signal notification not accepted: %s", outcome[0])
        except Exception as exc:  # a notification is a courtesy
            logger.warning("live signal notification failed: %s", type(exc).__name__)
        finally:
            global _pending
            with _pending_lock:
                _pending -= 1

    _POOL.submit(run)
