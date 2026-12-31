import os
import sys

import pytest
import sqlglot.errors
from sqlglot import exp

from sqlleaf.exception import SqlLeafException
from sqlleaf.models.query import InsertQuery, ValuesQuery
from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "postgres"


def test__values_paren(holder):
    sql = """
    (VALUES (1, 2));
    """
    h = holder(sql=sql, dialect=DIALECT)
    query = h.queries_original[0]
    assert isinstance(query, ValuesQuery)

    assert h.holders[0].transformed.statement.sql(dialect=DIALECT) == "SELECT 1 AS column1, 2 AS column2"

    assert h.paths == []
    assert len(h.nodes) == 0
    assert len(h.edges) == 0


def to_sql(expressions: list[exp.Expr]) -> list[str]:
    return [e.sql(dialect=DIALECT) for e in expressions]


def test__values_expression_star_expands_before_destination_columns(holder):
    sql = """
    CREATE TYPE pair AS (a INT, b TEXT);
    CREATE TABLE dest (a INT, b TEXT);
    INSERT INTO dest VALUES ((ROW(7, 'x')::pair).*);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT 7 AS a, 'x' AS b"
    )
    assert h.paths == [["literal[7]", "column[public.dest.a]"], ['literal["x"]', "column[public.dest.b]"]]


def test__values_whole_item_stars_in_lateral_rows(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE other (x INT, y TEXT);
    CREATE TABLE dest (a INT, b TEXT);
    INSERT INTO dest
    SELECT v.* FROM items p CROSS JOIN other q CROSS JOIN LATERAL (VALUES ((p.*)), (q.*)) v;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT v.column1 AS a, v.column2 AS b "
        "FROM public.items AS p CROSS JOIN public.other AS q CROSS JOIN LATERAL "
        "(SELECT p.a AS column1, p.b AS column2 UNION ALL SELECT q.x AS column1, q.y AS column2) AS v"
    )
    assert h.paths == [
        ["column[public.items.a]", "column[v.column1]", "column[public.dest.a]"],
        ["column[public.other.x]", "column[v.column1]", "column[public.dest.a]"],
        ["column[public.items.b]", "column[v.column2]", "column[public.dest.b]"],
        ["column[public.other.y]", "column[v.column2]", "column[public.dest.b]"],
    ]


def test__values_join_source_in_update(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    UPDATE target t
    SET last_name = v.ln
    FROM users u JOIN (VALUES ('Ann', 'X')) v(fn, ln) ON v.fn = u.first_name
    WHERE t.first_name = u.first_name;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target AS t (last_name) SELECT v.ln AS last_name FROM public.users AS u "
        "JOIN (SELECT 'Ann' AS fn, 'X' AS ln) AS v ON v.fn = u.first_name"
    )
    assert h.paths == [['literal["X"]', "column[v.ln]", "column[public.target.last_name]"]]


def test__values_join_source_in_insert_select(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    INSERT INTO target (last_name)
    SELECT v.ln
    FROM users u JOIN (VALUES ('Ann', 'X')) v(fn, ln) ON v.fn = u.first_name;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (last_name) SELECT v.ln AS last_name FROM public.users AS u "
        "JOIN (SELECT 'Ann' AS fn, 'X' AS ln) AS v ON v.fn = u.first_name"
    )
    assert h.paths == [['literal["X"]', "column[v.ln]", "column[public.target.last_name]"]]


def test__values_star_with_partial_lateral_column_aliases(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE dest (a INT, b TEXT);
    INSERT INTO dest SELECT v.* FROM items p CROSS JOIN LATERAL (VALUES (p.*)) v(x);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT v.x AS a, v.column2 AS b FROM public.items AS p "
        "CROSS JOIN LATERAL (SELECT p.a AS x, p.b AS column2) AS v(x)"
    )
    assert h.paths == [
        ["column[public.items.a]", "column[v.x]", "column[public.dest.a]"],
        ["column[public.items.b]", "column[v.column2]", "column[public.dest.b]"],
    ]


def test__values_star_feeds_outer_row_star(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE dest (result TEXT);
    INSERT INTO dest SELECT ROW(v.*) FROM items p CROSS JOIN LATERAL (VALUES (p.*)) v(x);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ROW(v.x, v.column2) AS result FROM public.items AS p "
        "CROSS JOIN LATERAL (SELECT p.a AS x, p.b AS column2) AS v(x)"
    )
    assert h.paths == [
        ["column[public.items.a]", "column[v.x]", "row[]", "column[public.dest.result]"],
        ["column[public.items.b]", "column[v.column2]", "row[]", "column[public.dest.result]"],
    ]


def test__values_whole_item_star_before_merge_default(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE dest (a INT, b TEXT, c INT DEFAULT 9);
    MERGE INTO dest USING items s ON FALSE WHEN NOT MATCHED THEN INSERT VALUES (s.*, DEFAULT);
    """
    h = holder(sql=sql, dialect=DIALECT)

    merge = h.holders[-1]
    assert merge.transformed.statement.sql(dialect=DIALECT) == (
        "MERGE INTO public.dest USING public.items AS s ON FALSE WHEN NOT MATCHED THEN INSERT VALUES (s.a, s.b, DEFAULT)"
    )
    assert merge.downstream_holders[0].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b, c) SELECT s.a AS a, s.b AS b, 9 AS c FROM public.items AS s"
    )
    assert h.paths == [
        ["column[public.items.a]", "column[public.dest.a]"],
        ["column[public.items.b]", "column[public.dest.b]"],
        ["literal[9]", "column[public.dest.c]"],
    ]


def test__values_standalone_single(holder):
    sql = """
    VALUES (1);
    """
    h = holder(sql=sql, dialect=DIALECT)
    query = h.queries_original[0]
    assert isinstance(query, ValuesQuery)

    assert h.holders[0].transformed.statement.sql(dialect=DIALECT) == "SELECT 1 AS column1"

    assert h.paths == []
    assert len(h.nodes) == 0
    assert len(h.edges) == 0


def test__values_standalone_multiple(holder):
    sql = """
    VALUES (1), (2);
    """
    h = holder(sql=sql, dialect=DIALECT)
    query = h.queries_original[0]
    assert isinstance(query, ValuesQuery)

    assert (
        h.holders[0].transformed.statement.sql(dialect=DIALECT) == "SELECT 1 AS column1 UNION ALL SELECT 2 AS column1"
    )

    assert h.paths == []
    assert len(h.nodes) == 0
    assert len(h.edges) == 0


def test__values_standalone_multiple_two(holder):
    sql = """
    VALUES (1, 1), (2, 3);
    """
    h = holder(sql=sql, dialect=DIALECT)
    query = h.queries_original[0]
    assert isinstance(query, ValuesQuery)

    assert (
        h.holders[0].transformed.statement.sql(dialect=DIALECT)
        == "SELECT 1 AS column1, 1 AS column2 UNION ALL SELECT 2 AS column1, 3 AS column2"
    )

    assert h.paths == []
    assert len(h.nodes) == 0
    assert len(h.edges) == 0


def test__values_parenthesized(holder):
    sql = """
    INSERT INTO fruit.raw (name, kind)
    (VALUES ('yellow', UPPER('banana')));
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert (
        h.holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.raw (name, kind) SELECT 'yellow' AS name, UPPER('banana') AS kind"
    )
    assert h.paths == [
        ['literal["yellow"]', "column[fruit.raw.name]"],
        ['literal["banana"]', "function[UPPER]", "column[fruit.raw.kind]"],
    ]
    assert [InsertQuery] == h.query_types


def test__values_nested_values(holder):
    sql = """
    INSERT INTO fruit.raw
    VALUES ('yellow', (VALUES(UPPER('banana'))));
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ['literal["yellow"]', "column[fruit.raw.name]"],
        ['literal["banana"]', "function[UPPER]", "column[fruit.raw.kind]"],
    ]
    assert [InsertQuery] == h.query_types


# TODO: print the transformed query for each to ensure correctness
def test__values_multiple(holder):
    sql = """
    INSERT INTO fruit.raw (name, kind)
    VALUES ('apple', UPPER('upper_apple')), ('orange', UPPER('upper_orange'));
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert (
        h.holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.raw (name, kind) SELECT 'apple' AS name, UPPER('upper_apple') AS kind UNION ALL SELECT 'orange' AS name, UPPER('upper_orange') AS kind"
    )
    assert h.paths == [
        ['literal["apple"]', "column[fruit.raw.name]"],
        ['literal["orange"]', "column[fruit.raw.name]"],
        ['literal["upper_apple"]', "function[UPPER]", "column[fruit.raw.kind]"],
        ['literal["upper_orange"]', "function[UPPER]", "column[fruit.raw.kind]"],
    ]
    assert [InsertQuery] == h.query_types
    assert len(h.nodes) == 8
    assert len(h.edges) == 6


def test__values_basic(holder):
    sql = """
    INSERT INTO fruit.raw
    VALUES ('yellow', UPPER('banana'));
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert (
        h.holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.raw (name, kind) SELECT 'yellow' AS name, UPPER('banana') AS kind"
    )
    assert h.paths == [
        ['literal["yellow"]', "column[fruit.raw.name]"],
        ['literal["banana"]', "function[UPPER]", "column[fruit.raw.kind]"],
    ]
    assert [InsertQuery] == h.query_types


def test__values_with_columns(holder):
    sql = """
    INSERT INTO fruit.raw (name, kind)
    VALUES ('yellow', UPPER('banana'));
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert (
        h.holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.raw (name, kind) SELECT 'yellow' AS name, UPPER('banana') AS kind"
    )
    assert h.paths == [
        ['literal["yellow"]', "column[fruit.raw.name]"],
        ['literal["banana"]', "function[UPPER]", "column[fruit.raw.kind]"],
    ]
    assert [InsertQuery] == h.query_types


def test__values_with_reordered_columns(holder):
    sql = """
    INSERT INTO fruit.raw (kind, name)
    VALUES (UPPER('banana'), 'yellow');
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert (
        h.holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.raw (kind, name) SELECT UPPER('banana') AS kind, 'yellow' AS name"
    )
    assert h.paths == [
        ['literal["yellow"]', "column[fruit.raw.name]"],
        ['literal["banana"]', "function[UPPER]", "column[fruit.raw.kind]"],
    ]
    assert [InsertQuery] == h.query_types


def test__values_with_alias_no_columns(holder):
    sql = """
    INSERT INTO fruit.raw (name, kind)
    SELECT *
    FROM (VALUES('yellow', UPPER('banana'))) v;
"""
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert (
        h.holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.raw (name, kind) SELECT v.column1 AS name, v.column2 AS kind FROM (SELECT 'yellow' AS column1, UPPER('banana') AS column2) AS v"
    )
    assert h.paths == [
        ['literal["yellow"]', "column[v.column1]", "column[fruit.raw.name]"],
        ['literal["banana"]', "function[UPPER]", "column[v.column2]", "column[fruit.raw.kind]"],
    ]
    assert [InsertQuery] == h.query_types


def test__values_with_alias_one_column(holder):
    sql = """
    INSERT INTO fruit.raw (name, kind)
    SELECT *
    FROM (VALUES('yellow', UPPER('banana'))) v(column1);
"""
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert (
        h.holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.raw (name, kind) SELECT v.column1 AS name, v.column2 AS kind FROM (SELECT 'yellow' AS column1, UPPER('banana') AS column2) AS v"
    )
    assert h.paths == [
        ['literal["yellow"]', "column[v.column1]", "column[fruit.raw.name]"],
        ['literal["banana"]', "function[UPPER]", "column[v.column2]", "column[fruit.raw.kind]"],
    ]
    assert [InsertQuery] == h.query_types


def test__values_with_alias_one_column_fails(holder):
    with pytest.raises(SqlLeafException) as e:
        sql = """
        INSERT INTO fruit.raw (name, kind)
        SELECT *
        FROM (VALUES('yellow', UPPER('banana'))) v(column2);
        """
        holder(sql=sql, dialect=DIALECT, with_tables=True)
    assert e.value.args[0].startswith("Statement has unresolved star column:")


def test__values_union_values(holder):
    with pytest.raises(sqlglot.errors.ParseError) as e:
        sql = """
        INSERT INTO fruit.raw (name, kind)
        VALUES('yellow') UNION VALUES ('orange');
        """
        holder(sql=sql, dialect=DIALECT, with_tables=True)
    assert e.value.args[0].startswith("Invalid expression / Unexpected token. Line 3, Col: 30.")


def test__values_union_values_simple(holder):
    sql = """
    INSERT INTO fruit.raw (name, age)
    SELECT 'yellow', 1 UNION VALUES ('orange', 10);
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)
    assert (
        h.holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.raw (name, age) SELECT 'yellow' AS name, 1 AS age UNION SELECT 'orange' AS name, 10 AS age"
    )
    assert h.paths == [
        ['literal["yellow"]', "column[fruit.raw.name]"],
        ['literal["orange"]', "column[fruit.raw.name]"],
        ["literal[1]", "column[fruit.raw.age]"],
        ["literal[10]", "column[fruit.raw.age]"],
    ]


def test__values_in_cte_nested_in_subquery(holder):
    sql = """
    CREATE TABLE fruit.raw (name TEXT, kind TEXT);
    INSERT INTO fruit.raw (name, kind)
    SELECT s.* FROM (WITH v(a, b) AS (VALUES ('yellow', 'banana'), ('orange', 'apple')) SELECT v.* FROM v) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert (
        h.holders[-1].transformed.statement.sql(dialect=DIALECT) == "INSERT INTO fruit.raw (name, kind) "
        "SELECT s.a AS name, s.b AS kind FROM (WITH v AS ("
        "SELECT 'yellow' AS a, 'banana' AS b UNION ALL SELECT 'orange' AS a, 'apple' AS b) "
        "SELECT v.a AS a, v.b AS b FROM v AS v) AS s"
    )
    assert h.paths == [
        ['literal["yellow"]', "column[v.a]", "column[s.a]", "column[fruit.raw.name]"],
        ['literal["orange"]', "column[v.a]", "column[s.a]", "column[fruit.raw.name]"],
        ['literal["banana"]', "column[v.b]", "column[s.b]", "column[fruit.raw.kind]"],
        ['literal["apple"]', "column[v.b]", "column[s.b]", "column[fruit.raw.kind]"],
    ]
