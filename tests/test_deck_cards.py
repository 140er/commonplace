"""Deck cards over the pipeline fixture, a card's runs and the board: card, strip, stack, summary, progress, motion."""

import shutil
import subprocess
from pathlib import Path


def test_deck_cards_node():
    node = shutil.which("node")
    assert node, "Node is required for the Deck cards checks"
    result = subprocess.run(
        [node, "--test", str(Path(__file__).with_name("deck_cards.mjs"))],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-8000:] + result.stderr[-2000:]
