import os
import sys

import pytest
from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import build_scope

from sqlleaf.mappings import ObjectMapping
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


ROW_STAR_INSERT_SQL = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE other (x INT, y TEXT);
    CREATE TABLE dest (result TEXT);
    INSERT INTO dest SELECT {expression} FROM items p CROSS JOIN other q;
"""


def test__row_whole_item_star_in_constructor(holder):
    h = holder(sql=ROW_STAR_INSERT_SQL.format(expression="ROW(p.*)"), dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ROW(p.a, p.b) AS result "
        "FROM public.items AS p CROSS JOIN public.other AS q"
    )
    assert h.paths == [
        ["column[public.items.a]", "function[ROW]", "column[public.dest.result]"],
        ["column[public.items.b]", "function[ROW]", "column[public.dest.result]"],
    ]


def test__row_whole_item_stars_preserve_item_order(holder):
    h = holder(sql=ROW_STAR_INSERT_SQL.format(expression="ROW(7, ((p.*)), q.*, 8)"), dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ROW(7, p.a, p.b, q.x, q.y, 8) AS result "
        "FROM public.items AS p CROSS JOIN public.other AS q"
    )
    assert h.paths == [
        ["literal[7]", "function[ROW]", "column[public.dest.result]"],
        ["column[public.items.a]", "function[ROW]", "column[public.dest.result]"],
        ["column[public.items.b]", "function[ROW]", "column[public.dest.result]"],
        ["column[public.other.x]", "function[ROW]", "column[public.dest.result]"],
        ["column[public.other.y]", "function[ROW]", "column[public.dest.result]"],
        ["literal[8]", "function[ROW]", "column[public.dest.result]"],
    ]


def test__row_whole_item_star_in_implicit_row(holder):
    h = holder(sql=ROW_STAR_INSERT_SQL.format(expression="(7, p.*)"), dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT (7, p.a, p.b) AS result "
        "FROM public.items AS p CROSS JOIN public.other AS q"
    )
    assert h.paths == [
        ["literal[7]", "column[public.dest.result]"],
        ["column[public.items.a]", "column[public.dest.result]"],
        ["column[public.items.b]", "column[public.dest.result]"],
    ]


def test__row_whole_item_star_in_nested_row(holder):
    h = holder(sql=ROW_STAR_INSERT_SQL.format(expression="ROW(ROW(p.*), 7)"), dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ROW(ROW(p.a, p.b), 7) AS result "
        "FROM public.items AS p CROSS JOIN public.other AS q"
    )
    assert h.paths == [
        ["column[public.items.a]", "function[ROW]", "function[ROW]", "column[public.dest.result]"],
        ["column[public.items.b]", "function[ROW]", "function[ROW]", "column[public.dest.result]"],
        ["literal[7]", "function[ROW]", "column[public.dest.result]"],
    ]


def test__row_whole_item_star_leaves_expression_star_unexpanded(holder):
    h = holder(sql=ROW_STAR_INSERT_SQL.format(expression="ROW((p).*, p.*)"), dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ROW((p).*, p.a, p.b) AS result "
        "FROM public.items AS p CROSS JOIN public.other AS q"
    )
    assert h.paths == [
        ["star[*]", "function[ROW]", "column[public.dest.result]"],
        ["column[public.items.a]", "function[ROW]", "column[public.dest.result]"],
        ["column[public.items.b]", "function[ROW]", "column[public.dest.result]"],
    ]


def test__row_whole_item_star_in_update(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE dest (a INT, b TEXT);
    UPDATE dest SET (a, b) = ROW(s.*) FROM items s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT s.a AS a, s.b AS b FROM public.items AS s"
    )
    assert h.paths == [
        ["column[public.items.a]", "column[public.dest.a]"],
        ["column[public.items.b]", "column[public.dest.b]"],
    ]


def test__row_whole_item_star_respects_source_scope(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE other (x INT, y TEXT);
    CREATE TABLE dest (outer_row TEXT, inner_row TEXT);
    INSERT INTO dest SELECT (SELECT ROW(p.*)), (SELECT ROW(p.*) FROM other p) FROM items p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (outer_row, inner_row) SELECT (SELECT ROW(p.a, p.b) AS _col_0) AS outer_row, "
        "(SELECT ROW(p.x, p.y) AS _col_0 FROM public.other AS p) AS inner_row FROM public.items AS p"
    )
    assert h.paths == [
        ["column[public.items.a]", "function[ROW]", "column[public.dest.outer_row]"],
        ["column[public.items.b]", "function[ROW]", "column[public.dest.outer_row]"],
        ["column[public.other.x]", "function[ROW]", "column[public.dest.inner_row]"],
        ["column[public.other.y]", "function[ROW]", "column[public.dest.inner_row]"],
    ]


def test__row_whole_item_star_from_unnest(holder):
    sql = """
    CREATE TABLE dest (result TEXT);
    INSERT INTO dest SELECT ROW(f.*) FROM UNNEST(ARRAY[1, 2]) WITH ORDINALITY AS f;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ROW(f.f, f.ordinality) AS result "
        "FROM UNNEST(ARRAY[1, 2]) WITH ORDINALITY AS f(f, ordinality)"
    )
    assert h.paths == [
        ["literal[1]", "array[]", "function[UNNEST]", "column[f.f]", "function[ROW]", "column[public.dest.result]"],
        ["literal[2]", "array[]", "function[UNNEST]", "column[f.f]", "function[ROW]", "column[public.dest.result]"],
        ["series[]", "column[f.ordinality]", "function[ROW]", "column[public.dest.result]"],
    ]


def test__row_whole_item_star_from_empty_source(holder):
    sql = """
    CREATE TABLE empty_source ();
    CREATE TABLE dest (a TEXT, b TEXT);
    INSERT INTO dest SELECT ROW(e.*), (e.*, 7) FROM empty_source e;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT ROW() AS a, ROW(7) AS b FROM public.empty_source AS e"
    )
    assert h.paths == [
        ["function[ROW]", "column[public.dest.a]"],
        ["literal[7]", "function[ROW]", "column[public.dest.b]"],
    ]


def test__row_star_in_array_subquery(holder):
    sql = """
    CREATE TABLE items (a INT);
    CREATE TABLE dest (result INT[]);
    INSERT INTO dest SELECT ARRAY(SELECT p.* FROM items p);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ARRAY(SELECT p.a AS a FROM public.items AS p) AS result"
    )
    assert h.paths == [["column[public.items.a]", "array[]", "column[public.dest.result]"]]


# TODO: bug - first inner column is dropped
def test__row_default_aliases(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest (b, c)
    SELECT f2, f3 FROM (SELECT (ROW('Alice'::text, 25, 10.0)).*) t;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (b, c) SELECT t.f2 AS b, t.f3 AS c FROM (SELECT 25 AS f2, 10.0 AS f3) AS t"
    )
    assert h.paths == [
        ["literal[25]", "column[t.f2]", "column[public.dest.b]"],
        ["literal[10.0]", "column[t.f3]", "column[public.dest.c]"],
    ]


def test__row_default_aliases_star(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest (a, b, c)
    SELECT * FROM (SELECT (ROW(5, 25, 10.0)).*) t;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b, c) "
        "SELECT t.f1 AS a, t.f2 AS b, t.f3 AS c FROM (SELECT 5 AS f1, 25 AS f2, 10.0 AS f3) AS t"
    )
    assert h.paths == [
        ["literal[5]", "column[t.f1]", "column[public.dest.a]"],
        ["literal[25]", "column[t.f2]", "column[public.dest.b]"],
        ["literal[10.0]", "column[t.f3]", "column[public.dest.c]"],
    ]


def test__row_composite_column(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dest2 (val my_type);
    INSERT INTO dest2 SELECT ROW(a, b, c)::my_type FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest2 (val) "
        "SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS val FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "function[ROW]", "function[CAST]", "column[public.dest2.val]"],
        ["column[public.t1.b]", "function[ROW]", "function[CAST]", "column[public.dest2.val]"],
        ["column[public.t1.c]", "function[ROW]", "function[CAST]", "column[public.dest2.val]"],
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
        ["literal[1]", "function[ROW]", "function[CAST]", "column[public.dest2.val]"],
        ['literal["x"]', "function[ROW]", "function[CAST]", "column[public.dest2.val]"],
        ["literal[2.0]", "function[ROW]", "function[CAST]", "column[public.dest2.val]"],
        ["literal[3]", "function[ROW]", "function[CAST]", "column[public.dest2.val]"],
        ['literal["y"]', "function[ROW]", "function[CAST]", "column[public.dest2.val]"],
        ["literal[4.0]", "function[ROW]", "function[CAST]", "column[public.dest2.val]"],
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
        ["column[public.t1.a]", "function[ROW]", "function[CAST]", "function[ARRAY_AGG]", "column[public.dest3.val]"],
        ["column[public.t1.b]", "function[ROW]", "function[CAST]", "function[ARRAY_AGG]", "column[public.dest3.val]"],
        ["column[public.t1.c]", "function[ROW]", "function[CAST]", "function[ARRAY_AGG]", "column[public.dest3.val]"],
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
            "function[ROW]",
            "function[CAST]",
            "function[JSONB_BUILD_OBJECT]",
            "column[public.dest4.val]",
        ],
        [
            "column[public.t1.b]",
            "function[ROW]",
            "function[CAST]",
            "function[JSONB_BUILD_OBJECT]",
            "column[public.dest4.val]",
        ],
        [
            "column[public.t1.c]",
            "function[ROW]",
            "function[CAST]",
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
        [
            "column[public.t1.a]",
            "function[ROW]",
            "function[CAST]",
            "function[ROW]",
            "function[CAST]",
            "column[public.dest5.val]",
        ],
        [
            "column[public.t1.b]",
            "function[ROW]",
            "function[CAST]",
            "function[ROW]",
            "function[CAST]",
            "column[public.dest5.val]",
        ],
        [
            "column[public.t1.c]",
            "function[ROW]",
            "function[CAST]",
            "function[ROW]",
            "function[CAST]",
            "column[public.dest5.val]",
        ],
        ["literal[39]", "function[CHR]", "function[ROW]", "function[CAST]", "column[public.dest5.val]"],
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
        ["column[public.t1.a]", "function[MAX]", "function[ROW]", "function[CAST]", "column[public.dest2.val]"],
        ["column[public.t1.b]", "function[ROW]", "function[CAST]", "column[public.dest2.val]"],
        ["column[public.t1.c]", "function[ROW]", "function[CAST]", "column[public.dest2.val]"],
    ]


def test__row_access_single_field(holder):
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


def test__row_access_multiple_fields(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest SELECT (ROW(a, b, c)::my_type).a, (ROW(a, b, c)::my_type).b FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT t1.a AS a, t1.b AS b FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[public.dest.a]"],
        ["column[public.t1.b]", "column[public.dest.b]"],
    ]


def test__row_access_wildcard_expansion(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest SELECT (ROW(a, b, c)::my_type).* FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b, c) SELECT t1.a AS a, t1.b AS b, t1.c AS c FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[public.dest.a]"],
        ["column[public.t1.b]", "column[public.dest.b]"],
        ["column[public.t1.c]", "column[public.dest.c]"],
    ]


def test__row_access_case_when(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest
    SELECT (CASE WHEN a > 2
                 THEN ROW(a, b, c)::my_type
                 ELSE ROW(0, 'default', 0.0)::my_type
            END).a
    FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a) "
        "SELECT CASE WHEN t1.a > 2 THEN t1.a ELSE 0 END AS a FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["literal[0]", "column[public.dest.a]"],
        ["column[public.t1.a]", "column[public.dest.a]"],
    ]


def test__row_access_cte(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest
    WITH cte AS (SELECT ROW(a, b, c)::my_type AS r FROM t1)
    SELECT (r).a, (r).b, (r).c FROM cte;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b, c) "
        "WITH cte AS (SELECT t1.a AS a, t1.b AS b, t1.c AS c FROM public.t1 AS t1) "
        "SELECT cte.a AS a, cte.b AS b, cte.c AS c FROM cte AS cte"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[cte.a]", "column[public.dest.a]"],
        ["column[public.t1.b]", "column[cte.b]", "column[public.dest.b]"],
        ["column[public.t1.c]", "column[cte.c]", "column[public.dest.c]"],
    ]


def test__row_access_lateral(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest
    SELECT (r).a, (r).b, (r).c
    FROM t1, LATERAL (SELECT ROW(a, b, c)::my_type AS r) AS sub;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b, c) "
        "SELECT sub.a AS a, sub.b AS b, sub.c AS c "
        "FROM public.t1 AS t1, LATERAL (SELECT t1.a AS a, t1.b AS b, t1.c AS c) AS sub"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[sub.a]", "column[public.dest.a]"],
        ["column[public.t1.b]", "column[sub.b]", "column[public.dest.b]"],
        ["column[public.t1.c]", "column[sub.c]", "column[public.dest.c]"],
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


def test__row_update_set_row(holder):
    sql = f"""
    {COMMON_SQL}
    UPDATE t1 SET (a, b) = ROW(a * 10, b || '!');
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql() == (
        "INSERT INTO public.t1 (a, b) SELECT t1.a * 10 AS a, t1.b || '!' AS b FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["literal[10]", "function[MUL]", "column[public.t1.a]", "function[MUL]"],
        ['literal["!"]', "function[DPIPE]", "column[public.t1.b]", "function[DPIPE]"],
        ["column[public.t1.a]", "function[MUL]", "column[public.t1.a]"],
        ["column[public.t1.b]", "function[DPIPE]", "column[public.t1.b]"],
    ]
