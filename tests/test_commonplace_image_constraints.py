"""The image build installs the exact versions in uv.lock, and the lock cannot drift from them."""

import re
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]
CONSTRAINTS = ROOT / "deploy" / "commonplace" / "constraints.txt"
REGENERATE = "uv export --no-dev --extra commonplace --no-emit-project --no-hashes --no-annotate"
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;]+)(?:\s*;.*)?$")


def _norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def _pinned():
    pins = set()
    for line in CONSTRAINTS.read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            match = _PIN.match(line.strip())
            assert match, f"constraints.txt line is not an exact pin: {line!r}"
            pins.add((_norm(match[1]), match[2]))
    return pins


def _lock():
    return tomllib.loads((ROOT / "uv.lock").read_text())["package"]


def _closure():
    """Every (name, version) the lock installs for ``mempalace[commonplace]``, markers ignored."""
    packages = _lock()
    versions = {}
    for package in packages:
        versions.setdefault(_norm(package["name"]), []).append(package)
    root = next(p for p in packages if p["name"] == "mempalace")
    todo = list(root.get("dependencies", [])) + list(root["optional-dependencies"]["commonplace"])
    seen = set()
    while todo:
        dep = todo.pop()
        name = _norm(dep["name"])
        for package in versions[name]:
            if dep.get("version") not in (None, package["version"]):
                continue
            key = (name, package["version"])
            if key not in seen:
                seen.add(key)
                todo += package.get("dependencies", [])
            for extra in dep.get("extra", []):  # e.g. uvicorn[standard]
                todo += package.get("optional-dependencies", {}).get(extra, [])
    return seen


def test_constraints_match_uv_lock_exactly():
    pinned, locked = _pinned(), _closure()
    assert pinned == locked, (
        f"deploy/commonplace/constraints.txt drifted from uv.lock; regenerate with `{REGENERATE}`. "
        f"only in constraints: {sorted(pinned - locked)}; only in lock: {sorted(locked - pinned)}"
    )


def test_embedding_stack_is_pinned_and_tokenizers_stays_below_one():
    names = {name for name, _ in _pinned()}
    assert {"chromadb", "tokenizers", "onnxruntime", "numpy", "huggingface-hub"} <= names
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    # tokenizers 1.0.0 dropped Tokenizer.enable_truncation, which chromadb's
    # ONNX MiniLM embedder calls, so every image warm-up check failed.
    assert "tokenizers>=0.15,<1" in project["dependencies"]
    (tokenizers,) = [v for n, v in _pinned() if n == "tokenizers"]
    assert int(tokenizers.split(".")[0]) < 1
