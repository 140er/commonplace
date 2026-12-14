#!/usr/bin/env python3
"""Latency of a scoped search, the way each real search pays for it.

Every figure includes what a search does on a new connection, because that is
what the callers do: the local search opens the fact graph per call, and the
gateway searches a private copy of the readable facts per request. Benchmarks
that reuse one warmed connection hide the cost of compiling the fact lookup.

Three parts, all on a seeded temporary palace:

- ``facts_local``: the fact half of a local search, unscoped and in one wing.
- ``facts_gateway``: the fact half of a gateway search (allow-listed facts).
- ``search``: ``search_memories`` end to end, unscoped and in one wing, per
  backend. Needs the cached local MiniLM model; skip with ``--no-search``.

A lookup that raises is counted under ``errors``, never timed as a success.

    uv run python benchmarks/scoped_search_bench.py
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

FACT_QUERIES = (
    "Entity 42",
    "what is the status of the project",
    "kestrel deploy port",
    "entity project owner",
)
DRAWER_QUERIES = (
    "authentication middleware",
    "what did we decide about the deployment configuration and the error handling",
    "database optimization",
    "backup retention",
)
TOPICS = (
    "authentication middleware",
    "database optimization",
    "error handling patterns",
    "deployment configuration",
    "testing strategy",
    "backup retention",
    "message queue retries",
    "dependency upgrades",
    "access control",
    "transaction isolation",
)
PREDICATES = ("status_of", "works_at", "deploy_port", "part_of", "owner_of")


def _summary(samples, errors):
    if not samples:
        return {"samples": 0, "errors": errors}
    ordered = sorted(samples)
    return {
        "samples": len(samples),
        "errors": errors,
        "median_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 3),
        "min_ms": round(ordered[0], 3),
    }


def _time(calls, samples):
    """Time ``samples`` calls, cycling through ``calls``; a raise is an error."""
    timings, errors = [], 0
    for index in range(samples):
        call = calls[index % len(calls)]
        start = time.perf_counter()
        try:
            failed = call() is False
        except Exception:
            failed = True
        elapsed = (time.perf_counter() - start) * 1000
        if failed:
            errors += 1
        else:
            timings.append(elapsed)
    return _summary(timings, errors)


def _seed_facts(palace, facts):
    from mempalace.knowledge_graph import KnowledgeGraph
    from mempalace.paths import knowledge_graph_path

    path = knowledge_graph_path(palace)
    with KnowledgeGraph(db_path=path) as kg:
        for i in range(facts):
            kg.add_triple(
                f"Entity {i % (facts // 4)} of the kestrel project",
                PREDICATES[i % len(PREDICATES)],
                f"owner {i} port {8000 + i}",
                wing=f"wing_{i % 5}",
            )
    return path


def bench_facts(palace, facts, samples):
    from mempalace.knowledge_graph import KnowledgeGraph
    from mempalace.searcher.facts import palace_facts, search_facts

    path = _seed_facts(palace, facts)

    def local(query, wing):
        return lambda: "facts_error" not in palace_facts(query, palace, wing=wing)

    report = {
        "facts_local": {
            "unscoped": _time([local(q, None) for q in FACT_QUERIES], samples),
            "wing": _time([local(q, "wing_3") for q in FACT_QUERIES], samples),
        }
    }
    with KnowledgeGraph(db_path=path) as kg:
        allow, after = [], None
        while True:
            page = kg.read_candidates(after)
            allow += [row for row in page["facts"] if row["wing"] == "wing_3"]
            after = page["next"]
            if after is None:
                break

        def gateway(query):
            return lambda: kg.read_projection(
                allow, lambda: search_facts(kg, query, limit=5), search=True
            )

        report["facts_gateway"] = {
            "allowed_facts": len(allow),
            "allow_listed": _time([gateway(q) for q in FACT_QUERIES], samples),
        }
    return report


def bench_search(palace, backend, drawers, samples):
    from mempalace.backends.embedding_wrapper import _embed_texts
    from mempalace.palace import get_collection
    from mempalace.searcher import search_memories

    templates = [
        f"Engineering notes about {topic}. Revision {revision}: record the decision, "
        "implementation, verification and operational follow-up for this component."
        for topic in TOPICS
        for revision in range(10)
    ]
    vectors = _embed_texts(templates)
    col = get_collection(palace, create=True, backend=backend)
    for start in range(0, drawers, 500):
        rows = range(start, min(start + 500, drawers))
        col.add(
            ids=[f"drawer-{i}" for i in rows],
            documents=[f"{templates[i % len(templates)]} Record {i:06d}." for i in rows],
            embeddings=[vectors[i % len(templates)] for i in rows],
            metadatas=[
                {
                    "wing": "engineering" if i % 2 == 0 else "ops",
                    "room": "notes" if i % 4 < 2 else "logs",
                    "source_file": f"record-{i}.txt",
                    "chunk_index": 0,
                }
                for i in rows
            ],
        )

    def search(query, filters):
        return lambda: "error" not in search_memories(query, palace, n_results=5, **filters)

    report = {}
    for scope, filters in (("unscoped", {}), ("wing", {"wing": "engineering"})):
        calls = [search(query, filters) for query in DRAWER_QUERIES]
        for call in calls:  # Load the model and the backend's caches first.
            call()
        report[scope] = _time(calls, samples)
    return report


def run(facts=2000, drawers=20_000, samples=40, backends=("sqlite_exact", "chroma"), search=True):
    os.environ["MEMPALACE_EMBEDDING_MODEL"] = "minilm"
    report = {
        "sqlite": sqlite3.sqlite_version,
        "python": sys.version.split()[0],
        "facts": facts,
        "drawers": drawers,
    }
    with tempfile.TemporaryDirectory(prefix="scoped-search-bench-") as root:
        palace = os.path.join(root, "facts")
        os.makedirs(palace)
        report.update(bench_facts(palace, facts, samples))
        report["search"] = {}
        for backend in backends if search else ():
            os.environ["MEMPALACE_BACKEND_EXPLICIT"] = backend
            palace = os.path.join(root, backend)
            _seed_facts(palace_dir(palace), facts)
            print(f"{backend}: {drawers} drawers", file=sys.stderr, flush=True)
            report["search"][backend] = bench_search(palace, backend, drawers, samples)
    return report


def palace_dir(path):
    os.makedirs(path, exist_ok=True)
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--facts", type=int, default=2000)
    parser.add_argument("--drawers", type=int, default=20_000)
    parser.add_argument("--samples", type=int, default=40)
    parser.add_argument("--backends", default="sqlite_exact,chroma")
    parser.add_argument("--no-search", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            run(
                args.facts,
                args.drawers,
                args.samples,
                tuple(name for name in args.backends.split(",") if name),
                not args.no_search,
            ),
            indent=2,
        )
    )
