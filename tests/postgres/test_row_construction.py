import os
import sys

import pytest
from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import build_scope

from sqlleaf.registry.mappings import ObjectMapping
from sqlleaf.processors.transformer.expressions.source_columns import resolve_source_columns
from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "postgres"

COMMON_SQL = """
CREATE TYPE my_type AS (a INT, b TEXT, c FLOAT);
CREATE TABLE t1 (a INT, b TEXT, c FLOAT);
CREATE TABLE dest (a INT, b TEXT, c FLOAT);
"""


def test__row_source_columns_from_scalar_function(holder):
    sql = """
    CREATE TABLE dest (a INT);
    INSERT INTO dest SELECT f.* FROM generate_series(1, 2) f;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a) SELECT f.f AS a FROM GENERATE_SERIES(1, 2) AS f(f)"
    )
    assert h.paths == [
        ["literal[1]", "function[GENERATE_SERIES]", "column[f.f]", "column[public.dest.a]"],
        ["literal[2]", "function[GENERATE_SERIES]", "column[f.f]", "column[public.dest.a]"],
    ]


def test__row_source_columns_from_registered_composite_udf(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE FUNCTION public.get_users() RETURNS users AS $$ SELECT m.* FROM users m $$ LANGUAGE SQL;
    INSERT INTO target SELECT f.* FROM get_users() f;
    """
    h = holder(sql=sql, dialect=DIALECT)
    mapping = h.holders[-1].original.object_mapping
    scope = build_scope(parse_one("SELECT f.* FROM public.get_users() f", dialect=DIALECT))

    assert resolve_source_columns("f", scope, mapping) == ["first_name", "last_name"]
    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT m.first_name AS first_name, m.last_name AS last_name FROM public.users AS m"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "column[public.target.first_name]"],
        ["column[public.users.last_name]", "column[public.target.last_name]"],
    ]


def test__row_source_columns_from_empty_table_ddl(holder):
    h = holder(sql="CREATE TABLE empty_source ();", dialect=DIALECT)
    mapping = h.holders[-1].original.object_mapping
    scope = build_scope(parse_one("SELECT e.* FROM empty_source e", dialect=DIALECT))

    assert resolve_source_columns("e", scope, mapping) == []
    assert h.paths == []


def test__row_source_columns_from_lateral_populate_record(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    INSERT INTO target SELECT f.*
    FROM public.users u CROSS JOIN LATERAL jsonb_populate_record(NULL::public.users, to_jsonb(u)) f;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT f.first_name AS first_name, f.last_name AS last_name "
        "FROM public.users AS u CROSS JOIN LATERAL "
        "JSONB_POPULATE_RECORD(CAST(NULL AS public.users), TO_JSONB(u.*)) AS f(first_name, last_name)"
    )
    assert h.paths == [
        [*source, "function[JSONB_POPULATE_RECORD]", f"column[f.{name}]", f"column[public.target.{name}]"]
        for source in (["null[NULL]", "function[CAST]"], ["column[public.users.*]", "function[TO_JSONB]"])
        for _ in range(4)
        for name in ("first_name", "last_name")
    ]


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT j.* FROM (t JOIN u USING (a)) j", ["a", "x", "y"]),
        ("SELECT j.* FROM (t JOIN u ON t.a = u.a) j", None),
        ("SELECT j.* FROM (t JOIN u USING (a)) j(merged)", ["merged", "x", "y"]),
        ("SELECT j.* FROM e j", []),
        ("SELECT j.* FROM missing j", None),
        ("SELECT j.* FROM (SELECT 1 AS a, 2 AS a) j", None),
        ("SELECT j.* FROM (SELECT 1, 2 + 3) j", None),
        ("SELECT j.* FROM (SELECT 1, 2 + 3) j(x, y)", ["x", "y"]),
        ("SELECT j.* FROM (SELECT LOWER(x), a::text FROM t) j", ["lower", "a"]),
        ("SELECT j.* FROM (VALUES (1, 2)) j", ["column1", "column2"]),
        ("WITH c AS (SELECT * FROM t) SELECT j.* FROM c j", ["x", "a"]),
        ("SELECT j.* FROM t p, unnest(ARRAY[p]) j", ["x", "a"]),
        ("SELECT j.* FROM t p, unnest(ARRAY[p.*]) j", ["x", "a"]),
        ("SELECT j.* FROM unnest(ARRAY[1, 2]) j", ["j"]),
        ("SELECT j.* FROM unnest(ARRAY[1, 2]) WITH ORDINALITY j", ["j", "ordinality"]),
        ("SELECT j.* FROM LATERAL unnest(ARRAY[1]) WITH ORDINALITY j", ["j", "ordinality"]),
        ("SELECT j.* FROM LATERAL unnest(ARRAY[1]) WITH ORDINALITY j(a, n)", ["a", "n"]),
        ("SELECT j.* FROM unnest(ARRAY[1], ARRAY[2]) j", None),
        ("SELECT j.* FROM unnest(ARRAY[1], ARRAY[2]) j(a)", ["a", "unnest"]),
        ("SELECT j.* FROM generate_series(1, 2) j", ["j"]),
    ],
)
def test__row_resolve_source_columns(sql, expected):
    mapping = ObjectMapping(dialect=DIALECT)
    for name, columns in [("t", {"x": "TEXT", "a": "INT"}), ("u", {"y": "TEXT", "a": "INT"}), ("e", {})]:
        mapping.add_table(exp.table_(name, db="public"), columns)
    statement = parse_one(sql, dialect=DIALECT)
    original = statement.copy()

    assert resolve_source_columns("j", build_scope(statement), mapping) == expected
    assert statement == original


def test__row_composite_column(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dest2 (val my_type);
    INSERT INTO dest2 SELECT ROW(a, b, c)::my_type FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest2 (val) SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS val FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "column[public.dest2.val:a]"],
        ["column[public.t1.b]", "row[]", "column[public.dest2.val:b]"],
        ["column[public.t1.c]", "row[]", "column[public.dest2.val:c]"],
    ]


def test__row_literal_values(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dest2 (val my_type);
    INSERT INTO dest2 VALUES (ROW(1, 'x', 2.0)::my_type), (ROW(3, 'y', 4.0)::my_type);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest2 (val) "
        "SELECT CAST(ROW(1, 'x', 2.0) AS my_type) AS val UNION ALL SELECT CAST(ROW(3, 'y', 4.0) AS my_type) AS val"
    )
    assert h.paths == [
        ["literal[1]", "row[]", "column[public.dest2.val:a]"],
        ['literal["x"]', "row[]", "column[public.dest2.val:b]"],
        ["literal[2.0]", "row[]", "column[public.dest2.val:c]"],
        ["literal[3]", "row[]", "column[public.dest2.val:a]"],
        ['literal["y"]', "row[]", "column[public.dest2.val:b]"],
        ["literal[4.0]", "row[]", "column[public.dest2.val:c]"],
    ]


def test__row_udf_argument(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest SELECT (ROW(a, b, c)::my_type).a FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a) SELECT t1.a AS a FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[public.dest.a]"],
    ]


def test__row_array_agg(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dest3 (val my_type[]);
    INSERT INTO dest3 SELECT array_agg(ROW(a, b, c)::my_type) FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest3 (val) "
        "SELECT ARRAY_AGG(CAST(ROW(t1.a, t1.b, t1.c) AS my_type)) AS val FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "function[ARRAY_AGG]", "column[public.dest3.val]"],
        ["column[public.t1.b]", "row[]", "function[ARRAY_AGG]", "column[public.dest3.val]"],
        ["column[public.t1.c]", "row[]", "function[ARRAY_AGG]", "column[public.dest3.val]"],
    ]


def test__row_jsonb(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dest4 (val JSONB);
    INSERT INTO dest4 SELECT jsonb_build_object('data', ROW(a, b, c)::my_type) FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest4 (val) "
        "SELECT JSONB_BUILD_OBJECT('data', CAST(ROW(t1.a, t1.b, t1.c) AS my_type)) AS val FROM public.t1 AS t1"
    )
    assert h.paths == [
        ['literal["data"]', "function[JSONB_BUILD_OBJECT]", "column[public.dest4.val]"],
        [
            "column[public.t1.a]",
            "row[]",
            "function[JSONB_BUILD_OBJECT]",
            "column[public.dest4.val]",
        ],
        [
            "column[public.t1.b]",
            "row[]",
            "function[JSONB_BUILD_OBJECT]",
            "column[public.dest4.val]",
        ],
        [
            "column[public.t1.c]",
            "row[]",
            "function[JSONB_BUILD_OBJECT]",
            "column[public.dest4.val]",
        ],
    ]


def test__row_nested_row(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TYPE outer_type AS (inner_val my_type, label TEXT);
    CREATE TABLE dest5 (val outer_type);
    INSERT INTO dest5 SELECT ROW(ROW(a, b, c)::my_type, chr(39))::outer_type FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[5].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest5 (val) "
        "SELECT CAST(ROW(CAST(ROW(t1.a, t1.b, t1.c) AS my_type), CHR(39)) AS outer_type) AS val "
        "FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "row[]", "column[public.dest5.val:inner_val.a]"],
        ["column[public.t1.b]", "row[]", "row[]", "column[public.dest5.val:inner_val.b]"],
        ["column[public.t1.c]", "row[]", "row[]", "column[public.dest5.val:inner_val.c]"],
        ["literal[39]", "function[CHR]", "row[]", "column[public.dest5.val:label]"],
    ]


# TODO: bug in the aliasing
def test__row_scalar_subquery(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dest2 (val my_type);
    INSERT INTO dest2 SELECT ROW((SELECT max(a) FROM t1), b, c)::my_type FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest2 (val) "
        "SELECT CAST(ROW((SELECT MAX(t1.a) AS _col_0 FROM public.t1 AS t1), t1.b, t1.c) AS my_type) AS val "
        "FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "function[MAX]", "row[]", "column[public.dest2.val:a]"],
        ["column[public.t1.b]", "row[]", "column[public.dest2.val:b]"],
        ["column[public.t1.c]", "row[]", "column[public.dest2.val:c]"],
    ]


# def test__row_unnest_array(holder):
#     sql = f"""
#     {COMMON_SQL}
#     INSERT INTO dest
#     SELECT (u).a, (u).b, (u).c
#     FROM unnest(ARRAY(SELECT ROW(a, b, c)::my_type FROM t1)) AS u;
#     """
#     h = holder(sql=sql, dialect=DIALECT)
#
#     assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
#         "INSERT INTO public.dest (a, b, c) SELECT u.a AS a, u.b AS b, u.c AS c FROM UNNEST(ARRAY(SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS row FROM public.t1 AS t1)) AS u"
#     )
#     # TODO: fix this - SELECT is embedded inside the ARRAY as a literal
#     assert h.paths == []
#     # assert h.paths == [
#     #     "column[t1.a]", "function[unnest]", "column[u.a]", "function[dest.a]",
#     #     "column[t1.b]", "function[unnest]", "column[u.b]", "function[dest.b]",
#     #     "column[t1.c]", "function[unnest]", "column[u.c]", "function[dest.c]"
#     # ]


def test__row_nested_into_composite_leaves(holder):
    sql = """
    CREATE TYPE "user" AS (x text, y text);
    CREATE TYPE val AS (p text, q "user");
    CREATE TABLE dest (v val);
    INSERT INTO dest (v) SELECT ROW('a', ROW('b', 'c'))::val;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (v) SELECT CAST(ROW('a', ROW('b', 'c')) AS val) AS v"
    )
    assert h.paths == [
        ['literal["a"]', "row[]", "column[public.dest.v:p]"],
        ['literal["b"]', "row[]", "row[]", "column[public.dest.v:q.x]"],
        ['literal["c"]', "row[]", "row[]", "column[public.dest.v:q.y]"],
    ]


def test__row_composite_column_copy_same_type(holder):
    sql = """
    CREATE TYPE pair AS (x INT, y TEXT);
    CREATE TABLE s (v pair);
    CREATE TABLE d (v pair);
    INSERT INTO d (v) SELECT v FROM s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert (
        h.holders[-1].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.d (v) SELECT s.v AS v FROM public.s AS s"
    )
    assert h.paths == [
        ["column[public.s.v:x]", "column[public.d.v:x]"],
        ["column[public.s.v:y]", "column[public.d.v:y]"],
    ]


def test__row_composite_field_access(holder):
    sql = """
    CREATE TYPE "user" AS (x text, y text);
    CREATE TYPE val AS (p text, q "user");
    CREATE TABLE s (v val);
    CREATE TABLE d (u "user");
    INSERT INTO d (u) SELECT (v).q FROM s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert (
        h.holders[-1].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.d (u) SELECT (s.v).q AS u FROM public.s AS s"
    )
    assert h.paths == [
        ["column[public.s.v:q.x]", "column[public.d.u:x]"],
        ["column[public.s.v:q.y]", "column[public.d.u:y]"],
    ]


def test__row_to_jsonb_many_to_one(holder):
    sql = """
    CREATE TABLE s (a INT, b TEXT);
    CREATE TABLE d (j JSONB);
    INSERT INTO d (j) SELECT to_jsonb(ROW(a, b)) FROM s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.d (j) SELECT TO_JSONB(ROW(s.a, s.b)) AS j FROM public.s AS s"
    )
    assert h.paths == [
        ["column[public.s.a]", "row[]", "function[TO_JSONB]", "column[public.d.j]"],
        ["column[public.s.b]", "row[]", "function[TO_JSONB]", "column[public.d.j]"],
    ]


def test__row_anonymous_record(holder):
    sql = """
    CREATE TABLE s (a INT, b TEXT);
    CREATE TABLE d (x INT);
    INSERT INTO d (x) WITH c AS (SELECT ROW(a, b) AS r FROM s) SELECT (r).f1 FROM c;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.d (x) WITH c AS (SELECT ROW(s.a, s.b) AS r FROM public.s AS s) SELECT (c.r).f1 AS x FROM c AS c"
    )
    assert h.paths == [["column[public.s.a]", "row[]", "column[c.r]", "column[public.d.x]"]]
    assert h.nodes_full == [
        "row[type=record position=[query_depth=1 query_width=0 statement=2 select=0]]",
        "column[name=r type=UNKNOWN properties=[kind=cte table=c] position=[statement=2]]",
        "column[name=x type=INT properties=[kind=table table=d schema=public]]",
        "column[name=a type=INT properties=[kind=table table=s schema=public]]",
        "column[name=b type=TEXT properties=[kind=table table=s schema=public]]",
    ]


def test__row_case_branches(holder):
    sql = """
    CREATE TYPE val AS (p INT, q INT);
    CREATE TABLE s (flag BOOLEAN, a INT, b INT, c INT, d INT);
    CREATE TABLE dest (v val);
    INSERT INTO dest (v) SELECT CASE WHEN flag THEN ROW(a, b)::val ELSE ROW(c, d)::val END FROM s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (v) SELECT CASE WHEN s.flag THEN CAST(ROW(s.a, s.b) AS val) "
        "ELSE CAST(ROW(s.c, s.d) AS val) END AS v FROM public.s AS s"
    )
    assert sorted(h.paths) == [
        ["column[public.s.a]", "row[]", "column[public.dest.v:p]"],
        ["column[public.s.b]", "row[]", "column[public.dest.v:q]"],
        ["column[public.s.c]", "row[]", "column[public.dest.v:p]"],
        ["column[public.s.d]", "row[]", "column[public.dest.v:q]"],
    ]
