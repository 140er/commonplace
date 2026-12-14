- **Owns:**

  - The scopes `agents:publish` and `agents:send` (`policy.py`; both blocked for untrusted tokens, `agents:send` also for standard), `commonplace.live` in `extensions.MODULES`, and `ControlDB.set_connection_live_scopes`, which grants or withdraws only `agents:send` and `threads:read` on an active PAT for a workspace owner and audits `connection.live_scopes`.
