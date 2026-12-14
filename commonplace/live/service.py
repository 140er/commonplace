"""Install the live bridge as a user service: one command, no further prompts.

``commonplace live install --hub URL --host mac --t3 t3-mac`` copies the stdlib-only bridge to
``~/.commonplace/live/bridge.py``, writes a private env file (the token is read from stdin or
``COMMONPLACE_LIVE_TOKEN``, never from the command line), and starts a launchd agent (macOS)
or a systemd user unit (Linux). Running it again updates the copy and restarts the service.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

LABEL = "dev.commonplace.live"
_LAUNCHD = Path("Library/LaunchAgents") / f"{LABEL}.plist"
_SYSTEMD = Path(".config/systemd/user/commonplace-live.service")
_PATH = "{home}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"


def _quote(value: str) -> str:
    if "'" in value or "\n" in value:
        raise ValueError("values cannot contain quotes or line breaks")
    return f"'{value}'"


def render_env(values: dict) -> str:
    return "".join(f"{k}={_quote(v)}\n" for k, v in values.items() if v)


def render_launchd(python: str, script: Path, env_file: Path, log: Path, home: Path) -> bytes:
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [python, "-I", str(script), "--env-file", str(env_file)],
            "EnvironmentVariables": {"PATH": _PATH.format(home=home)},
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 10,
            "ProcessType": "Background",
            "StandardOutPath": str(log),
            "StandardErrorPath": str(log),
        }
    )


def render_systemd(python: str, script: Path, env_file: Path, home: Path) -> str:
    return (
        "[Unit]\nDescription=Commonplace live bridge\nAfter=network-online.target\n\n"
        "[Service]\n"
        f"Environment=PATH={_PATH.format(home=home)}\n"
        f"ExecStart={python} -I {script} --env-file {env_file}\n"
        "Restart=always\nRestartSec=5\nUMask=0077\n\n"
        "[Install]\nWantedBy=default.target\n"
    )


def _write_private(path: Path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data if isinstance(data, bytes) else data.encode())
    os.replace(tmp, path)


def install(
    *,
    hub: str,
    host: str,
    token: str,
    label: str = "",
    t3: str = "t3",
    t3_home: str = "",
    claude: bool = True,
    home: Path | None = None,
    python: str = "",
    kind: str = "auto",
    run=subprocess.run,
    activate: bool = True,
) -> dict:
    home = Path(home or Path.home())
    if kind == "auto":
        kind = {"darwin": "launchd", "linux": "systemd"}.get(sys.platform, "")
    if kind not in ("launchd", "systemd"):
        raise ValueError("choose launchd or systemd")
    if not token:
        raise ValueError("a connection token with agents:publish is required")
    base = home / ".commonplace" / "live"
    script = base / "bridge.py"
    env_file = base / "bridge.env"
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copyfile(Path(__file__).with_name("bridge.py"), script)
    os.chmod(script, 0o600)
    _write_private(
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
    python = (
        python
        or shutil.which("python3", path="/usr/bin:/usr/local/bin:/opt/homebrew/bin")
        or sys.executable
    )
    if kind == "launchd":
        unit = home / _LAUNCHD
        _write_private(
            unit, render_launchd(python, script, env_file, base / "bridge.log", home), 0o644
        )
        if activate:
            uid = os.getuid()
            run(["launchctl", "bootout", f"gui/{uid}/{LABEL}"], capture_output=True)
            run(["launchctl", "bootstrap", f"gui/{uid}", str(unit)], check=True)
    else:
        unit = home / _SYSTEMD
        _write_private(unit, render_systemd(python, script, env_file, home), 0o644)
        if activate:
            run(["systemctl", "--user", "daemon-reload"], check=True)
            run(["systemctl", "--user", "enable", "--now", "commonplace-live.service"], check=True)
            run(["systemctl", "--user", "restart", "commonplace-live.service"], check=True)
    return {"kind": kind, "unit": str(unit), "script": str(script), "env_file": str(env_file)}
