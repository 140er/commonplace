- **Owns:**

  - `deploy/commonplace/constraints.txt`: the exact versions of `.[commonplace]` taken from `uv.lock` (regenerate with `uv export --no-dev --extra commonplace --no-emit-project --no-hashes --no-annotate`).

- **Promises:**

  - The image build installs with `pip install -c constraints.txt ".[commonplace]"`, so it gets the locked, tested packages and not whatever PyPI published last; the MiniLM warm-up check stays in the Dockerfile.

- **How it fails:**

  - A stale `constraints.txt` fails `tests/test_commonplace_image_constraints.py` instead of the production image build.
