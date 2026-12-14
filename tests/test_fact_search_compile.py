"""A scoped fact lookup must stay cheap to compile, on every SQLite build.

SQLite copies a CTE's whole definition for each reference. The scoped rules
as one statement needed about 23,000 copies: roughly 95 ms to compile on each
new connection (every gateway search opens one), and newer SQLite builds
refuse the statement outright ("too many CTEs", "nested too deep"). The
lookup now shares the scope's matches through two temporary tables.
"""

import re
import sqlite3

import pytest

from mempalace import fact_index
from mempalace.knowledge_graph import KnowledgeGraph
from mempalace.searcher import facts as fact_search

_CTE = re.compile(r"(?:, |WITH )(\w+)(?:\(term\))? AS (?:MATERIALIZED )?\(")


def _cte_copies(sql):
    """How many CTE definitions SQLite expands to compile ``sql``."""
    bodies, names, last = {}, [], 0
    for match in _CTE.finditer(sql):
        if match.start() < last:
            continue  # Inside the previous definition.
        depth, end = 1, match.end()
        while depth:
            depth += {"(": 1, ")": -1}.get(sql[end], 0)
            end += 1
        names.append(match.group(1))
        bodies[match.group(1)] = sql[match.end() : end - 1]
        last = end
    cost = {}

    def copies(text, known):
        return sum(
            len(re.findall(r"(?:FROM|JOIN) " + name + r"\b", text)) * cost[name] for name in known
        )

    for index, name in enumerate(names):
        cost[name] = 1 + copies(bodies[name], names[:index])
    return copies(sql[last:], names)


def _statements(kg, operation):
    calls = []
    kg._conn().set_trace_callback(calls.append)
    try:
        result = operation()
    finally:
        kg._conn().set_trace_callback(None)
    return result, [sql for sql in calls if sql.startswith("WITH")]


def _seed(kg):
    for i in range(40):
        kg.add_triple(f"Kestrel service {i}", "deploy_port", str(8000 + i), wing="shared")
        kg.add_triple(f"Kestrel vault {i}", "deploy_port", str(9000 + i), wing="vault")


@pytest.mark.parametrize(
    "scope", [{"wings": ["shared"]}, {"wings": ["shared"], "as_of": "2030-01-01"}]
)
def test_scoped_lookup_compiles_few_cte_copies(scope):
    with KnowledgeGraph.empty() as kg:
        _seed(kg)
        found, statements = _statements(
            kg, lambda: fact_search.search_facts(kg, "kestrel service port", limit=None, **scope)
        )
        assert {fact["wing"] for fact in found} == {"shared"} and len(found) == 40
        assert len(statements) == 2
        assert max(_cte_copies(sql) for sql in statements) < 1000
        assert not kg._conn().in_transaction


def test_allow_listed_search_reads_only_allowed_facts():
    with KnowledgeGraph.empty() as kg:
        _seed(kg)
        allow = [row for row in kg.read_candidates()["facts"] if row["wing"] == "shared"][:7]
        found = kg.read_projection(
            allow,
            lambda: fact_search.search_facts(kg, "kestrel port", limit=None),
            search=True,
        )
        assert {fact["id"] for fact in found} == {row["id"] for row in allow}


def test_scoped_lookup_keeps_an_open_transaction_open():
    with KnowledgeGraph.empty() as kg:
        _seed(kg)
        conn = kg._conn()
        conn.execute("BEGIN")
        try:
            found = fact_search.search_facts(kg, "kestrel", wings=["vault"], limit=None)
            assert len(found) == 40 and conn.in_transaction
        finally:
            conn.rollback()


def _scope_rows(conn):
    return sum(
        conn.execute(f"SELECT count(*) FROM temp.{table}").fetchone()[0]
        for table in ("fact_search_scope", "fact_search_scope_matches")
    )


def test_scoped_lookup_leaves_its_temporary_tables_empty():
    with KnowledgeGraph.empty() as kg:
        _seed(kg)
        conn = kg._conn()
        assert len(fact_search.search_facts(kg, "kestrel", wings=["vault"], limit=None)) == 40
        assert _scope_rows(conn) == 0 and not conn.in_transaction


def test_interrupted_scoped_lookup_leaves_the_connection_usable():
    with KnowledgeGraph.empty() as kg:
        _seed(kg)
        conn = kg._conn()
        fact_search.search_facts(kg, "kestrel", wings=["vault"], limit=None)
        conn.set_progress_handler(lambda: 1, 200)
        try:
            with pytest.raises(sqlite3.OperationalError):
                fact_search.search_facts(kg, "kestrel service port", wings=["vault"], limit=None)
        finally:
            conn.set_progress_handler(None, 0)
        assert _scope_rows(conn) == 0 and not conn.in_transaction
        assert len(fact_search.search_facts(kg, "kestrel", wings=["vault"], limit=None)) == 40


def test_scoped_lookup_reads_a_read_only_graph(tmp_path):
    path = tmp_path / "kg.sqlite3"
    with KnowledgeGraph(db_path=str(path)) as kg:
        _seed(kg)
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = fact_index.candidates(
            conn, {"kestrel"}, " AND t.wing IN (?)", ["shared"], limit=5, common_term_fraction=0.2
        )
        assert {row["wing"] for row in rows} == {"shared"}
    finally:
        conn.close()


def test_unscoped_lookup_stays_one_statement():
    with KnowledgeGraph.empty() as kg:
        _seed(kg)
        found, statements = _statements(
            kg, lambda: fact_search.search_facts(kg, "kestrel", limit=3)
        )
        assert len(found) == 3 and len(statements) == 1
