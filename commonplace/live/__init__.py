"""Live agent threads: status, streams and chat for every agent host, in one place.

Bridges on each host (``commonplace live bridge``) publish their threads; the owner's browser
follows them over SSE and agents use ``live_status`` / ``live_read`` / ``live_send``.
"""

from commonplace.live import pairing, routes, tools  # noqa: F401  (tools register at import)


def install(gateway):
    if getattr(gateway, "live_installed", False):
        return
    routes.install(gateway)
    pairing.install(gateway)
    gateway.live_installed = True
