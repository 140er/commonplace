"""Browser-free chat state and device seen-id contracts."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES = [
    "none",
    "waiting",
    "working",
    "deadline",
    "no_answer",
    "acknowledged",
    "older_agent",
    "quick_reply",
    "non_work",
    "latest_request",
    "private_status",
    "people_unread",
    "agents_unread",
    "answers_unread",
    "handoffs_unread",
    "receipts_unread",
    "seen_boundaries",
    "duplicates",
    "baseline",
    "baseline_cursors",
    "ids_only",
    "reload",
    "isolation",
    "clear_board",
    "clear_user",
    "storage_denied",
    "malformed_store",
    "pure",
]


def test_g01_backend_attention_contract():
    from commonplace.chat.types import ACK_WAIT_S, HANDOFF_CODES

    assert ACK_WAIT_S == 300
    assert set(HANDOFF_CODES) == {"filed", "file_failed", "claimed", "no_access"}


def test_g02_reply_page_is_person_scoped():
    source = (ROOT / "commonplace/chat/routes.py").read_text()
    assert "for_user=principal.user_id" in source
    assert 'payload["me"] = {"user": principal.user_id' in source
