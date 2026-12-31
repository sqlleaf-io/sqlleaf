import os
import sys

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

from sqlleaf.models.query import InsertQuery, UpdateQuery

DIALECT = "postgres"


def test__merge_only_update(holder):
    sql = """
    MERGE INTO fruit.processed AS t
    USING fruit.raw AS s
    ON t.kind = s.kind
    WHEN MATCHED THEN
        UPDATE SET name = s.name;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.name]", "column[fruit.processed.name]"],
    ]
    assert len(h.nodes) == 2
    assert len(h.queries_original) == 1
    assert [UpdateQuery] == list(map(type, [ch.original for ch in h.holders[0].downstream_holders]))
    assert (
        h.holders[0].downstream_holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.processed AS t (name) SELECT s.name AS name FROM fruit.raw AS s"
    )


def test__merge_only_insert(holder):
    sql = """
    MERGE INTO fruit.processed AS t
    USING fruit.raw AS s
    ON t.kind = s.kind
    WHEN NOT MATCHED THEN
        INSERT (label) VALUES (s.kind);
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.kind]", "column[fruit.processed.label]"],
    ]
    assert len(h.nodes) == 2
    assert len(h.queries_original) == 1
    assert [InsertQuery] == list(map(type, [ch.original for ch in h.holders[0].downstream_holders]))
    assert (
        h.holders[0].downstream_holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.processed AS t (label) SELECT s.kind AS label FROM fruit.raw AS s"
    )


def test__merge_with_function(holder):
    sql = """
    MERGE INTO fruit.processed AS t
    USING fruit.raw AS s
    ON t.kind = s.kind
    WHEN MATCHED THEN
        UPDATE SET name = LOWER(s.name);
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.name]", "function[LOWER]", "column[fruit.processed.name]"],
    ]
    assert len(h.nodes) == 3
    assert len(h.queries_original) == 1
    assert [UpdateQuery] == list(map(type, [ch.original for ch in h.holders[0].downstream_holders]))
    assert (
        h.holders[0].downstream_holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.processed AS t (name) SELECT LOWER(s.name) AS name FROM fruit.raw AS s"
    )


def test__merge_two_identical_insert_clauses(holder):
    sql = """
    MERGE INTO fruit.processed AS t
    USING fruit.raw AS s
    ON t.kind = s.kind
    WHEN NOT MATCHED THEN
        INSERT (label) VALUES (s.kind)
    WHEN NOT MATCHED THEN
        INSERT (label) VALUES (s.kind);
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.kind]", "column[fruit.processed.label]"],
        ["column[fruit.raw.kind]", "column[fruit.processed.label]"],
    ]
    assert len(h.nodes) == 2
    assert len(h.queries_original) == 1
    assert [InsertQuery, InsertQuery] == list(map(type, [ch.original for ch in h.holders[0].downstream_holders]))
    assert (
        h.holders[0].downstream_holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.processed AS t (label) SELECT s.kind AS label FROM fruit.raw AS s"
    )
    assert (
        h.holders[0].downstream_holders[1].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.processed AS t (label) SELECT s.kind AS label FROM fruit.raw AS s"
    )


def test__merge_with_values_in_insert(holder):
    sql = """
    MERGE INTO fruit.processed AS t
    USING fruit.raw AS s
    ON t.kind = s.kind
    WHEN NOT MATCHED THEN
        INSERT (label, name) VALUES (s.kind, 'apple');
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        [
            'literal["apple"]',
            "column[fruit.processed.name]",
        ],
        ["column[fruit.raw.kind]", "column[fruit.processed.label]"],
    ]
    assert len(h.nodes) == 4
    assert len(h.queries_original) == 1
    assert [InsertQuery] == list(map(type, [ch.original for ch in h.holders[0].downstream_holders]))
    assert (
        h.holders[0].downstream_holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.processed AS t (label, name) SELECT s.kind AS label, 'apple' AS name FROM fruit.raw AS s"
    )


def test__merge_simple_update_and_insert(holder):
    sql = """
    MERGE INTO fruit.processed AS t
    USING fruit.raw AS s
    ON t.kind = s.kind
    WHEN MATCHED THEN
        UPDATE SET name = s.name
    WHEN NOT MATCHED THEN
        INSERT (label) VALUES (s.kind);
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.name]", "column[fruit.processed.name]"],
        ["column[fruit.raw.kind]", "column[fruit.processed.label]"],
    ]
    assert len(h.nodes) == 4
    assert len(h.queries_original) == 1
    assert [UpdateQuery, InsertQuery] == list(map(type, [ch.original for ch in h.holders[0].downstream_holders]))
    assert (
        h.holders[0].downstream_holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.processed AS t (name) SELECT s.name AS name FROM fruit.raw AS s"
    )
    assert (
        h.holders[0].downstream_holders[1].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.processed AS t (label) SELECT s.kind AS label FROM fruit.raw AS s"
    )


def test__merge_using_select(holder):
    sql = """
    MERGE INTO fruit.processed AS t
    USING (SELECT kind, name FROM fruit.raw) AS s
    ON t.kind = s.kind
    WHEN MATCHED THEN
        UPDATE SET name = s.name
    WHEN NOT MATCHED THEN
        INSERT (kind, label) VALUES (s.kind, s.name);
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.name]", "column[fruit.processed.label]"],
        ["column[fruit.raw.name]", "column[fruit.processed.name]"],
        ["column[fruit.raw.kind]", "column[fruit.processed.kind]"],
    ]


def test__merge_using_values(holder):
    sql = """
    CREATE TABLE target (id INT);

    MERGE INTO target AS t
    USING (VALUES (1)) AS v(id)
    ON t.id = v.id
    WHEN NOT MATCHED THEN
        INSERT (id) VALUES (v.id);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["literal[1]", "column[v.id]", "column[public.target.id]"]]
    assert (
        h.holders[-1].downstream_holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target AS t (id) SELECT v.id AS id FROM (SELECT 1 AS id) AS v"
    )


# TODO: test two merge queries that have an identical inner query
#  expect: the two inner queries are identical (and preserved), but they have different parents


def test__merge_returning_star_with_star_subquery_source(holder):
    sql = """
    CREATE TABLE t (id int, val int);
    CREATE TABLE s (sid int, v2 int);
    CREATE TABLE out_t (a int, b int, c int, d int);

    WITH m AS (
        MERGE INTO t USING (SELECT * FROM s) AS src ON t.id = src.sid
        WHEN MATCHED THEN UPDATE SET val = src.v2
        RETURNING *
    )
    INSERT INTO out_t (a, b, c, d) SELECT id, val, sid, v2 FROM m;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[public.t.id]", "column[m.id]", "column[public.out_t.a]"],
        ["column[public.s.sid]", "column[m.sid]", "column[public.out_t.c]"],
        ["column[public.s.v2]", "column[m.v2]", "column[public.out_t.d]"],
        ["column[public.s.v2]", "column[public.t.val]", "column[m.val]", "column[public.out_t.b]"],
    ]
    assert (
        h.holders[-1].transformed.statement.sql(dialect=DIALECT)
        == "WITH m AS (SELECT t.id AS id, t.val AS val, s.sid AS sid, s.v2 AS v2 FROM public.t AS t JOIN public.s AS s ON t.id = s.sid) INSERT INTO public.out_t (a, b, c, d) SELECT m.id AS a, m.val AS b, m.sid AS c, m.v2 AS d FROM m AS m"
    )


def test__merge_returning_star_into_merge(holder):
    sql = """
    CREATE TABLE t (id int, val int);
    CREATE TABLE s (sid int, v2 int);
    CREATE TABLE t2 (id int, val int);

    WITH m AS (
        MERGE INTO t USING (SELECT * FROM s) AS src ON t.id = src.sid
        WHEN MATCHED THEN UPDATE SET val = src.v2
        RETURNING *
    )
    MERGE INTO t2 USING m ON t2.id = m.id WHEN MATCHED THEN UPDATE SET val = m.sid;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[public.s.sid]", "column[m.sid]", "column[public.t2.val]"]]
    assert (
        h.holders[-1].transformed.statement.sql(dialect=DIALECT)
        == "WITH m AS (SELECT t.id AS id, t.val AS val, s.sid AS sid, s.v2 AS v2 FROM public.t AS t JOIN public.s AS s ON t.id = s.sid) MERGE INTO public.t2 USING m ON m.id = t2.id WHEN MATCHED THEN UPDATE SET val = m.sid"
    )
