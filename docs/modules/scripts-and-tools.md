## scripts-and-tools

- **Paths:** `scripts/`, `tools/`, `benchmarks/`
- **Owns:**

  - Phase 4 of the rewrite (16 Dec 2026), part 3: `scripts/web-build/`, the bundler of the old frontend, is deleted; the fresh-user journey teardown waits up to 180 s for an in-flight memory write.

  - Phase 4 of the rewrite (16 Dec 2026), part 2: `scripts/capy_art.py`, the art generator of the old Deck, is deleted with its test.

  - Maintenance and release scripts, review tooling, evaluation scripts and benchmarks.

- **Promises:**

  - Release email login waits for the accessible signed-in Board region (new signup) or the signed-in shell (return login) after identity checks; step failure details retain exception messages through the shared credential redactor.

  - Import release checks retain owner listing and exact read-back and require the write-only bearer to receive the not-found response without metadata.

  - Disposable release instances create the parent model cache before launching workers, so downloaded weights survive instance cleanup; each gateway, workspace database and model session stays separate.

  - Scripts are run by hand or by the release process; none runs on import or ships in the package.

  - Benchmarks are informational and never gate a change.

  - `benchmarks/thread_search.py` uses deterministic synthetic chunks, exports complete search lists for revision comparisons, and reports p50/p95 latency.


- **How it fails:**

  - A script can rot unnoticed between releases; benchmark numbers vary with the machine.

- **Tests:**

  - `tests/test_commonplace_release_gate.py`, `tests/test_backfill_authored_at.py`; benchmarks run under the `benchmark` marker only.
