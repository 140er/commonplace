- **Tests:**

  - `tests/test_live_e2e_t3.py` sends a message through a real gateway and the shipped live bridge to a real T3 thread and waits for its answer; it runs only with `COMMONPLACE_LIVE_E2E_THREAD` set, on a host with a running T3 server.
