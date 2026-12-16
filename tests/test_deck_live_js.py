"""The Live screen: route, upserts, thread order, pending outbox, escaped markup and the mount contract."""

import shutil
import subprocess
from pathlib import Path


def test_live_screen_node():
    node = shutil.which("node")
    assert node, "Node is required for the Live screen checks"
    result = subprocess.run(
        [node, "--test", str(Path(__file__).with_name("deck_live.mjs"))],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-8000:] + result.stderr[-2000:]
