- **Tests:**

  - `tests/test_deploy_dockerfile.py` fails if the production Dockerfile runs an unconstrained `pip install`, if its constraints do not come from the frozen `uv export` of `uv.lock`, or if uv reaches the runtime stage. It reads the Dockerfile text only, so it needs no Docker.
