### Compute overview clock test: let each read land before the clock moves (15 Dec 2026)

One browser test of the compute overview failed intermittently in the required checks of an unrelated PR ("Automatic updates are paused" expected, an empty note found). Decisions:

- **A read's own timeout is a fake timer.** The page clock is faked in that test, so the 10 s read timeout fires when the test steps the clock, not after 10 real seconds. The test stepped the clock while a reply was still on its way, the read timed out and the page said it could not refresh. The app is right to do so; the test now waits until every read has been answered and handled before it steps the clock.
- **The workspaces list adds a read at an arbitrary time.** A changed cloud-workspaces list makes the overview read again on its next ten-second clock tick, so the number of automatic reads depended on which load finished first. The test lets that tick pass and counts from one explicit read of the settled page.
- Measured: before, the two cases passed 7 of 10 runs each under CPU and fsync load; after, 10 of 10. With 1.2 s of server latency on the overview and 2 s on the workspaces list the old test fails both cases and the new one passes both.
