- **Tests:**

  - `tests/test_commonplace_image_constraints.py` checks that `deploy/commonplace/constraints.txt` lists exactly the packages and versions `uv.lock` installs for `mempalace[commonplace]`, that the embedding stack is pinned and that `tokenizers` stays below 1; `tests/test_commonplace_deploy.py` checks the Dockerfile uses it.
