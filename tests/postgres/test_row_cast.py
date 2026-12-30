import os
import sys

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "postgres"

COMMON_SQL = """
CREATE TYPE my_type AS (a INT, b TEXT, c FLOAT);
CREATE TABLE t1 (a INT, b TEXT, c FLOAT);
CREATE TABLE dest AS SELECT * FROM t1 WITH NO DATA;
"""


def test__row_cast_alias_to_composite_column(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dr (r my_type);
    INSERT INTO dr SELECT ROW(a, b, c)::my_type AS r FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dr (r) SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS r FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "column[public.dr.r:a]"],
        ["column[public.t1.b]", "row[]", "column[public.dr.r:b]"],
        ["column[public.t1.c]", "row[]", "column[public.dr.r:c]"],
    ]


def test__row_cast_alias_whole_record_from_cte(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dr (r my_type);
    INSERT INTO dr WITH cte AS (SELECT ROW(a, b, c)::my_type AS r FROM t1) SELECT r FROM cte;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dr (r) "
        "WITH cte AS (SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS r FROM public.t1 AS t1) "
        "SELECT cte.r AS r FROM cte AS cte"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "column[cte.r]", "column[public.dr.r:a]"],
        ["column[public.t1.b]", "row[]", "column[cte.r]", "column[public.dr.r:b]"],
        ["column[public.t1.c]", "row[]", "column[cte.r]", "column[public.dr.r:c]"],
    ]


def test__row_cast_alias_whole_record_in_function(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dj (j JSONB);
    INSERT INTO dj WITH cte AS (SELECT ROW(a, b, c)::my_type AS r FROM t1) SELECT to_jsonb(r) FROM cte;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dj (j) "
        "WITH cte AS (SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS r FROM public.t1 AS t1) "
        "SELECT TO_JSONB(cte.r) AS j FROM cte AS cte"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "column[cte.r]", "function[TO_JSONB]", "column[public.dj.j]"],
        ["column[public.t1.b]", "row[]", "column[cte.r]", "function[TO_JSONB]", "column[public.dj.j]"],
        ["column[public.t1.c]", "row[]", "column[cte.r]", "function[TO_JSONB]", "column[public.dj.j]"],
    ]


def test__row_cast_alias_whole_record_from_subquery(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dr (r my_type);
    INSERT INTO dr SELECT r FROM (SELECT ROW(a, b, c)::my_type AS r FROM t1) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dr (r) "
        "SELECT s.r AS r FROM (SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS r FROM public.t1 AS t1) AS s"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "column[s.r]", "column[public.dr.r:a]"],
        ["column[public.t1.b]", "row[]", "column[s.r]", "column[public.dr.r:b]"],
        ["column[public.t1.c]", "row[]", "column[s.r]", "column[public.dr.r:c]"],
    ]


def test__row_cast_alias_mixed_whole_record_and_field_access(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dr (r my_type, a INT);
    INSERT INTO dr WITH cte AS (SELECT ROW(a, b, c)::my_type AS r FROM t1) SELECT r, (r).a FROM cte;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dr (r, a) "
        "WITH cte AS (SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS r FROM public.t1 AS t1) "
        "SELECT cte.r AS r, (cte.r).a AS a FROM cte AS cte"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "column[cte.r]", "column[public.dr.a]"],
        ["column[public.t1.a]", "row[]", "column[cte.r]", "column[public.dr.r:a]"],
        ["column[public.t1.b]", "row[]", "column[cte.r]", "column[public.dr.r:b]"],
        ["column[public.t1.c]", "row[]", "column[cte.r]", "column[public.dr.r:c]"],
    ]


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


def test__row_cast_field_converts_literal(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE d1 (a INT);
    INSERT INTO d1 SELECT (ROW(1.5, 'x', 2.0)::my_type).a FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.d1 (a) SELECT CAST(1.5 AS INT) AS a FROM public.t1 AS t1"
    )
    assert h.paths == [["literal[1.5]", "function[CAST]", "column[public.d1.a]"]]


def test__row_cast_field_converts_mismatched_column(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE d1 (a INT);
    INSERT INTO d1 SELECT (ROW(t1.c, t1.b, t1.a)::my_type).a FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.d1 (a) SELECT CAST(t1.c AS INT) AS a FROM public.t1 AS t1"
    )
    assert h.paths == [["column[public.t1.c]", "function[CAST]", "column[public.d1.a]"]]


# The cast isn't present because it's already INT -> INT
def test__row_cast_field_keeps_matching_column(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE d1 (a INT);
    INSERT INTO d1 SELECT (ROW(t1.a, t1.b, t1.c)::my_type).a FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.d1 (a) SELECT t1.a AS a FROM public.t1 AS t1"
    )
    assert h.paths == [["column[public.t1.a]", "column[public.d1.a]"]]


def test__row_cast_star_converts_literals(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest SELECT (ROW(1.5, 2, 3)::my_type).* FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b, c) SELECT CAST(1.5 AS INT) AS a, CAST(2 AS TEXT) AS b, "
        "CAST(3 AS DOUBLE PRECISION) AS c FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["literal[1.5]", "function[CAST]", "column[public.dest.a]"],
        ["literal[2]", "function[CAST]", "column[public.dest.b]"],
        ["literal[3]", "function[CAST]", "column[public.dest.c]"],
    ]


def test__row_cast_field_converts_in_case_branch(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE d1 (a INT);
    INSERT INTO d1
    SELECT (CASE WHEN a > 2 THEN ROW(1.5, b, c)::my_type ELSE ROW(a, b, c)::my_type END).a FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.d1 (a) SELECT CASE WHEN t1.a > 2 THEN CAST(1.5 AS INT) ELSE t1.a END AS a "
        "FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[public.d1.a]"],
        ["literal[1.5]", "function[CAST]", "column[public.d1.a]"],
    ]


def test__row_cast_star_function_union_all(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE TYPE person AS (first_name TEXT, last_name TEXT);
    CREATE FUNCTION get_users() RETURNS person AS $$ SELECT m.* FROM users m LIMIT 1 $$ LANGUAGE SQL;
    INSERT INTO target (first_name, last_name)
    SELECT (v.r).* FROM (
        SELECT ROW(g.*)::person AS r FROM get_users() g
        UNION ALL
        SELECT ROW(u.*)::person FROM public.users u
    ) v;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT (v.r).first_name AS first_name, (v.r).last_name AS last_name FROM ("
        "SELECT CAST(ROW(g.first_name, g.last_name) AS person) AS r "
        "FROM (SELECT m.first_name AS first_name, m.last_name AS last_name FROM public.users AS m LIMIT 1) AS g "
        "UNION ALL "
        "SELECT CAST(ROW(u.first_name, u.last_name) AS person) AS row FROM public.users AS u) AS v"
    )
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "column[g.first_name]",
            "row[]",
            "column[v.r]",
            "column[public.target.first_name]",
        ],
        ["column[public.users.first_name]", "row[]", "column[v.r]", "column[public.target.first_name]"],
        [
            "column[public.users.last_name]",
            "column[g.last_name]",
            "row[]",
            "column[v.r]",
            "column[public.target.last_name]",
        ],
        ["column[public.users.last_name]", "row[]", "column[v.r]", "column[public.target.last_name]"],
    ]


def test__row_cast_star_column_alias_derived_table_expands_fields(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE TYPE person AS (first_name TEXT, last_name TEXT);
    CREATE FUNCTION get_users() RETURNS person AS $$ SELECT m.* FROM users m LIMIT 1 $$ LANGUAGE SQL;
    INSERT INTO target (first_name, last_name)
    SELECT (r).* FROM (SELECT ROW(g.*)::person r FROM get_users() g) q(r);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT (q.r).first_name AS first_name, (q.r).last_name AS last_name FROM ("
        "SELECT CAST(ROW(g.first_name, g.last_name) AS person) AS r "
        "FROM (SELECT m.first_name AS first_name, m.last_name AS last_name FROM public.users AS m LIMIT 1) AS g) AS q"
    )
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "column[g.first_name]",
            "row[]",
            "column[q.r]",
            "column[public.target.first_name]",
        ],
        [
            "column[public.users.last_name]",
            "column[g.last_name]",
            "row[]",
            "column[q.r]",
            "column[public.target.last_name]",
        ],
    ]


ROW_CAST_DERIVED_SETUP = """
CREATE TYPE t AS (x INT, y TEXT);
CREATE TABLE src (a NUMERIC);
CREATE TABLE dest (x INT, y TEXT);
"""


# TODO: a cast between different types should be 'TRANSFORM' rather than 'DIRECT'
def test__row_cast_derived_table_field_casts_to_field_type(holder):
    sql = (
        ROW_CAST_DERIVED_SETUP
        + """
    INSERT INTO dest (x) SELECT (s.r).x FROM (SELECT ROW(1.5, 'a')::t AS r) s;
    """
    )
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (x) SELECT (s.r).x AS x FROM (SELECT CAST(ROW(1.5, 'a') AS t) AS r) AS s"
    )
    assert h.paths == [["literal[1.5]", "row[]", "column[s.r]", "column[public.dest.x]"]]


def test__row_cast_derived_table_column_casts_to_field_type(holder):
    sql = (
        ROW_CAST_DERIVED_SETUP
        + """
    INSERT INTO dest (x) SELECT (s.r).x FROM (SELECT ROW(a, 'a')::t AS r FROM src) s;
    """
    )
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (x) SELECT (s.r).x AS x FROM (SELECT CAST(ROW(src.a, 'a') AS t) AS r FROM public.src AS src) AS s"
    )
    assert h.paths == [["column[public.src.a]", "row[]", "column[s.r]", "column[public.dest.x]"]]
