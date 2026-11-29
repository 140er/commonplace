### Rules SQL deadline tests control each phase

This belongs to the Decisions section.

- Card #678: setup descheduling may legitimately expire a deadline before SQLite opens, raising `TimeoutError`; expiry during SQL raises `OperationalError` with `interrupted`. Test these outcomes separately using a controlled monotonic clock and the production progress callback, then freeze time for rollback and final rule-content assertions. The SQL correctness test no longer needs the `timing` marker. Production deadlines and the separate wall-clock p95 and locked-store assertions remain unchanged.
