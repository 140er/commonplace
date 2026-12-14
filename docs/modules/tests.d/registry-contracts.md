- **Owns:**

  - `tests/test_registry_contracts.py` fails when an MCP tool function is neither in `TOOLS` nor listed as an internal helper, when a `TOOLS` entry lacks a callable handler, object schema or description, and when a CLI subcommand has no route in `main()` or a route has no subcommand.
