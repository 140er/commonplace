"""``commonplace live install``: copy the stdlib bridge, write its private env file, start it.

The token is read from stdin or ``COMMONPLACE_LIVE_TOKEN``, never from the command line. The
one-click path (the Live page's Add host command) runs the same ``bridge.install_service``
from the downloaded bridge itself.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from commonplace.live import bridge


def _quote(value: str) -> str:
    if "\n" in value or ("'" in value and '"' in value):
        raise ValueError("values cannot contain line breaks or both quote kinds")
    return f'"{value}"' if "'" in value else f"'{value}'"


def render_env(values: dict) -> str:
    return "".join(f"{k}={_quote(v)}\n" for k, v in values.items() if v)


def install(
    *,
    hub: str,
    host: str,
    token: str,
    label: str = "",
    t3: str = "auto",
    t3_home: str = "",
    claude: bool = True,
    home: Path | None = None,
    python: str = "",
    kind: str = "auto",
    run=subprocess.run,
    activate: bool = True,
) -> dict:
    if not token:
        raise ValueError("a connection token with agents:publish is required")
    base = Path(home or Path.home()) / ".commonplace" / "live"
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    script, env_file = base / "bridge.py", base / "bridge.env"
    shutil.copyfile(Path(bridge.__file__), script)
    script.chmod(0o600)
    bridge._write_private(
        env_file,
        render_env(
            {
                "COMMONPLACE_URL": hub.rstrip("/"),
                "COMMONPLACE_LIVE_TOKEN": token,
                "COMMONPLACE_LIVE_HOST": host,
                "COMMONPLACE_LIVE_LABEL": label,
                "COMMONPLACE_LIVE_T3": t3,
                "COMMONPLACE_LIVE_T3_HOME": t3_home,
                "COMMONPLACE_LIVE_CLAUDE": "1" if claude else "0",
            }
        ),
    )
    return bridge.install_service(
        script, env_file, kind=kind, home=home, python=python or None, run=run, activate=activate
    )
