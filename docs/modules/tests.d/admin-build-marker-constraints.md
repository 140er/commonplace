- **Owns:**

  - `tests/test_admin_instance_controls.py::test_build_marker_recipe_and_compose` checks that the image writes the build-commit marker before it installs the app, now matching the install line that uses the locked constraints (`pip install -c constraints.txt ".[commonplace]"`).
