import os
import sys

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "postgres"

COMMON_SQL = """
CREATE TYPE my_type AS (a INT, b TEXT, c FLOAT);
CREATE TABLE t1 (a INT, b TEXT, c FLOAT);
CREATE TABLE dest (a INT, b TEXT, c FLOAT);
"""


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
        "INSERT INTO public.dest (a) SELECT CASE WHEN t1.a > 2 THEN t1.a ELSE 0 END AS a FROM public.t1 AS t1"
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
        "WITH cte AS (SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS r FROM public.t1 AS t1) "
        "SELECT (cte.r).a AS a, (cte.r).b AS b, (cte.r).c AS c FROM cte AS cte"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "column[cte.r]", "column[public.dest.a]"],
        ["column[public.t1.b]", "row[]", "column[cte.r]", "column[public.dest.b]"],
        ["column[public.t1.c]", "row[]", "column[cte.r]", "column[public.dest.c]"],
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
        "SELECT (sub.r).a AS a, (sub.r).b AS b, (sub.r).c AS c "
        "FROM public.t1 AS t1, LATERAL (SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS r) AS sub"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "column[sub.r]", "column[public.dest.a]"],
        ["column[public.t1.b]", "row[]", "column[sub.r]", "column[public.dest.b]"],
        ["column[public.t1.c]", "row[]", "column[sub.r]", "column[public.dest.c]"],
    ]


def test__row_access_lateral_over_derived_row_cast_from_udf(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE TYPE person AS (first_name TEXT, last_name TEXT);
    CREATE FUNCTION get_users() RETURNS person AS $$ SELECT m.* FROM users m LIMIT 1 $$ LANGUAGE SQL;
    INSERT INTO public.target (first_name, last_name)
    SELECT s.first_name, s.last_name FROM (SELECT ROW(g.*)::person AS r FROM get_users() g) x CROSS JOIN LATERAL (SELECT (x.r).*) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT s.first_name AS first_name, s.last_name AS last_name "
        "FROM (SELECT CAST(ROW(g.first_name, g.last_name) AS person) AS r "
        "FROM (SELECT m.first_name AS first_name, m.last_name AS last_name FROM public.users AS m LIMIT 1) AS g) AS x "
        "CROSS JOIN LATERAL (SELECT (x.r).first_name AS first_name, (x.r).last_name AS last_name) AS s"
    )
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "column[g.first_name]",
            "row[]",
            "column[x.r]",
            "column[s.first_name]",
            "column[public.target.first_name]",
        ],
        [
            "column[public.users.last_name]",
            "column[g.last_name]",
            "row[]",
            "column[x.r]",
            "column[s.last_name]",
            "column[public.target.last_name]",
        ],
    ]


def test__row_access_comma_lateral_whole_row_of_function_alias(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE FUNCTION get_user() RETURNS users AS $$ SELECT m.* FROM users m LIMIT 1 $$ LANGUAGE SQL;
    INSERT INTO public.target (first_name, last_name) SELECT s.* FROM get_user() g, LATERAL (SELECT (g).*) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT s.first_name AS first_name, s.last_name AS last_name "
        "FROM (SELECT m.first_name AS first_name, m.last_name AS last_name FROM public.users AS m LIMIT 1) AS g, "
        "LATERAL (SELECT g.first_name AS first_name, g.last_name AS last_name) AS s"
    )
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "column[g.first_name]",
            "column[s.first_name]",
            "column[public.target.first_name]",
        ],
        ["column[public.users.first_name]", "column[s.first_name]", "column[public.target.first_name]"],
        [
            "column[public.users.last_name]",
            "column[g.last_name]",
            "column[s.last_name]",
            "column[public.target.last_name]",
        ],
        ["column[public.users.last_name]", "column[s.last_name]", "column[public.target.last_name]"],
    ]


def test__row_access_lateral_star_over_row_cast_from_column_pair(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE TYPE person AS (first_name TEXT, last_name TEXT);
    INSERT INTO public.target (first_name, last_name)
    SELECT (s.r).* FROM public.users u CROSS JOIN LATERAL (SELECT ROW(u.first_name, u.last_name)::person AS r) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT (s.r).first_name AS first_name, (s.r).last_name AS last_name "
        "FROM public.users AS u CROSS JOIN LATERAL (SELECT CAST(ROW(u.first_name, u.last_name) AS person) AS r) AS s"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "row[]", "column[s.r]", "column[public.target.first_name]"],
        ["column[public.users.last_name]", "row[]", "column[s.r]", "column[public.target.last_name]"],
    ]


def test__row_access_star_over_row_cast_in_cte_from_udf(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE TYPE person AS (first_name TEXT, last_name TEXT);
    CREATE FUNCTION get_users() RETURNS person AS $$ SELECT m.* FROM users m LIMIT 1 $$ LANGUAGE SQL;
    INSERT INTO public.target (first_name, last_name)
    WITH c AS (SELECT ROW(g.*)::person AS r FROM get_users() g) SELECT (c.r).* FROM c;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "WITH c AS (SELECT CAST(ROW(g.first_name, g.last_name) AS person) AS r "
        "FROM (SELECT m.first_name AS first_name, m.last_name AS last_name FROM public.users AS m LIMIT 1) AS g) "
        "SELECT (c.r).first_name AS first_name, (c.r).last_name AS last_name FROM c AS c"
    )
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "column[g.first_name]",
            "row[]",
            "column[c.r]",
            "column[public.target.first_name]",
        ],
        [
            "column[public.users.last_name]",
            "column[g.last_name]",
            "row[]",
            "column[c.r]",
            "column[public.target.last_name]",
        ],
    ]
