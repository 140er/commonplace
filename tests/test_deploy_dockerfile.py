"""The production image installs the versions uv.lock pins, not the newest PyPI releases."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = ROOT / "deploy" / "commonplace" / "Dockerfile"


def _logical_lines(text):
    return [line.strip() for line in re.sub(r"\\\n", " ", text).splitlines()]


def test_every_pip_install_is_bound_to_the_lock():
    lines = _logical_lines(DOCKERFILE.read_text())
    installs = [line for line in lines if re.match(r"RUN .*\bpip install\b", line)]
    assert installs, "the image must install the project"
    for line in installs:
        # A bare `pip install ".[commonplace]"` resolves the newest releases
        # (tokenizers 1.0.0 removed enable_truncation and broke the build).
        assert re.search(r"\bpip install\b.*\s-c\s+\S+", line), line


def test_constraints_come_from_the_frozen_lockfile():
    text = DOCKERFILE.read_text()
    lines = _logical_lines(text)
    export = next(line for line in lines if "uv export" in line)
    for flag in ("--frozen", "--no-dev", "--no-emit-project", "--extra commonplace"):
        assert flag in export
    produced = re.search(r"--output-file\s+(\S+)", export)[1]
    assert any(re.fullmatch(r"COPY pyproject\.toml uv\.lock \./", line) for line in lines)
    # The file the install reads is the one the lock stage wrote.
    copy = next(line for line in lines if line.startswith("COPY --from=locked-requirements"))
    source, target = copy.split()[2:4]
    assert Path(source).name == produced
    install = next(line for line in lines if "pip install" in line)
    assert re.search(rf"\s-c\s+{re.escape(target)}\s", install)
    # uv exists only in the lock stage, never in the runtime image.
    runtime = text.rsplit("\nFROM ", 1)[1]
    assert "astral-sh/uv" not in runtime


def test_lockfile_pins_the_embedder_versions_the_build_check_needs():
    lock = (ROOT / "uv.lock").read_text()
    assert re.search(r'name = "tokenizers"\nversion = "0\.', lock)
