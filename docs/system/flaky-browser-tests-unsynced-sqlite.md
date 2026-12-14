### Flaky browser tests: wait for the state, not the clock (14 Dec 2026)

Three browser tests failed intermittently in the required checks of an unrelated PR. Decisions:

- **Wait for the state each test asserts.** The priority save is awaited (its PATCH response) before the page reloads; the read that Resume starts is awaited before the filter and Refresh are used, because Refresh pressed during a read is not a second read; the import dialog is used only once its rules redraw has settled. No timeout was raised, no test skipped, nothing retried.
- **Throwaway databases skip fsync in these fixtures.** The in-process gateway commits on nearly every request, so a page load on a disk with tens of milliseconds per fsync took seconds and the 15 s wait for the Import button timed out. The `unsynced_sqlite` fixture opens the fixture databases with `synchronous=OFF`; the tests check what the page shows, not that a commit survives a power cut. Measured: on a 35 ms fsync disk the memory import file passed 2 of 10 before and 10 of 10 after (about 220 s down to 22 s).
