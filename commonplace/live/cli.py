"""``commonplace live``: run or install this host's live bridge (client side, no data dir)."""

from __future__ import annotations

import json
import os
import sys


def add_parsers(sub) -> None:
    live = sub.add_parser("live", help="publish this host's agent threads to Commonplace")
    actions = live.add_subparsers(dest="action", required=True)
    s = actions.add_parser("bridge", help="run the bridge in the foreground")
    s.add_argument("--env-file")
    s.add_argument("--once", action="store_true", help="publish one batch and exit")
    s.set_defaults(func=cmd_bridge)
    s = actions.add_parser(
        "install",
        help="install and start the bridge as a user service; reads the token from stdin "
        "or COMMONPLACE_LIVE_TOKEN",
    )
    s.add_argument("--hub", required=True, help="e.g. https://app.cmmn.dev")
    s.add_argument("--host", required=True, help="host id, e.g. mac or t3code-home")
    s.add_argument("--label", default="")
    s.add_argument("--t3", default="auto", help="T3 CLI command, auto, or off")
    s.add_argument("--t3-home", default="", help="T3 data dir (default: $T3CODE_HOME or ~/.t3)")
    s.add_argument("--no-claude", action="store_true", help="do not follow Claude Code transcripts")
    s.add_argument("--service", choices=("auto", "launchd", "systemd"), default="auto")
    s.set_defaults(func=cmd_install)


def cmd_bridge(args) -> int:
    from commonplace.live import bridge

    argv = (["--env-file", args.env_file] if args.env_file else []) + (
        ["--once"] if args.once else []
    )
    bridge.main(argv)
    return 0


def cmd_install(args) -> int:
    from commonplace.live import service

    token = os.environ.get("COMMONPLACE_LIVE_TOKEN", "").strip()
    if not token and not sys.stdin.isatty():
        token = sys.stdin.readline().strip()
    result = service.install(
        hub=args.hub,
        host=args.host,
        token=token,
        label=args.label,
        t3=args.t3,
        t3_home=args.t3_home,
        claude=not args.no_claude,
        kind=args.service,
    )
    print(json.dumps(result))
    return 0
