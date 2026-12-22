import os
import sys

import pytest

from sqlleaf.exception import SqlLeafException
from sqlleaf.models.query import CTASQuery
from sqlleaf.typing import SqlObjectType
from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


DIALECT = "postgres"


def test__ctas_with_no_data(holder):
    sql = """
    CREATE TABLE fruit.cooked AS
    SELECT name, age FROM fruit.raw
    WITH NO DATA;

    INSERT INTO fruit.cooked (name, age)
    SELECT 'apple', 10;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [['literal["apple"]', "column[fruit.cooked.name]"], ["literal[10]", "column[fruit.cooked.age]"]]
    assert len(h.nodes) == 4
    assert len(h.edges) == 2


def test__ctas_union_all_with_no_data_has_no_lineage(holder):
    sql = """
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE new_t AS SELECT * FROM users UNION ALL SELECT * FROM users WITH NO DATA;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == []
    assert len(h.nodes) == 0
    assert len(h.edges) == 0


def test__ctas_no_schema_adds_default_schema(holder):
    sql = """
    CREATE TABLE new AS SELECT 1 AS name;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["literal[1]", "column[public.new.name]"]]
    assert h.queries_transformed[0].statement.sql() == "CREATE TABLE public.new AS SELECT 1 AS name"


values_exprs = [
    "VALUES (1, 'Alice'), (2, 'Bob');",
    "SELECT * FROM (VALUES (1, 'Alice'), (2, 'Bob'));",
    "SELECT * FROM (SELECT * FROM (VALUES (1, 'Alice'), (2, 'Bob')));",
]


@pytest.mark.parametrize("expr", values_exprs)
def test__ctas_with_values(holder, expr):
    sql = f"""
    CREATE TABLE fruit.raw(id, name) AS
    {expr}
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["literal[1]", "column[fruit.raw.id]"],
        ["literal[2]", "column[fruit.raw.id]"],
        ['literal["Alice"]', "column[fruit.raw.name]"],
        ['literal["Bob"]', "column[fruit.raw.name]"],
    ]
    assert len(h.nodes) == 6
    assert len(h.edges) == 4


def test__ctas_with_values_no_column_names(holder):
    sql = """
    CREATE TABLE fruit.raw AS
    VALUES (1, 'Alice'), (2, 'Bob');
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["literal[1]", "column[fruit.raw.column1]"],
        ["literal[2]", "column[fruit.raw.column1]"],
        ['literal["Alice"]', "column[fruit.raw.column2]"],
        ['literal["Bob"]', "column[fruit.raw.column2]"],
    ]
    assert len(h.nodes) == 6
    assert len(h.edges) == 4
    query: CTASQuery = h.holders[0].transformed
    assert query.source_info.type == SqlObjectType.UNION
    assert query.target_info.type == SqlObjectType.TABLE
    expected_query = "CREATE TABLE fruit.raw AS SELECT 1 AS column1, 'Alice' AS column2 UNION ALL SELECT 2 AS column1, 'Bob' AS column2"
    assert query.statement.sql(dialect=DIALECT) == expected_query


def test__ctas_with_execute(holder):
    sql = """
    PREPARE plan AS SELECT name, kind FROM fruit.raw;
    CREATE TABLE fruit.cooked AS EXECUTE plan;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.name]", "column[fruit.cooked.name]"],
        ["column[fruit.raw.kind]", "column[fruit.cooked.kind]"],
    ]
    assert len(h.nodes) == 4
    assert len(h.edges) == 2

    # Original
    query: CTASQuery = h.holders[1].original
    assert query.source_info.type == SqlObjectType.PREPARED_STATEMENT
    assert query.target_info.type == SqlObjectType.TABLE

    # Substituted
    query: CTASQuery = h.holders[1].transformed
    assert query.source_info.type == SqlObjectType.SELECT
    assert query.target_info.type == SqlObjectType.TABLE
    expected_query = "CREATE TABLE fruit.cooked AS SELECT raw.name AS name, raw.kind AS kind FROM fruit.raw AS raw"
    assert query.statement.sql(dialect=DIALECT) == expected_query


def test__ctas_execute_missing_params_fails(holder):
    sql = """
    PREPARE my_plan AS SELECT $1 AS col1;
    CREATE TABLE fruit.cooked AS EXECUTE my_plan;
    """
    with pytest.raises(
        SqlLeafException, match=r"Wrong number of parameters for prepared statement \(expected: 1, actual: 0\)"
    ):
        holder(sql=sql, dialect=DIALECT)


def test__ctas_execute_with_params(holder):
    sql = """
    PREPARE my_plan AS SELECT $1 AS col1;
    CREATE TABLE fruit.cooked AS EXECUTE my_plan(5);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["literal[5]", "column[fruit.cooked.col1]"]]
    assert any("literal[name=5" in n for n in h.nodes_full)
    assert any("name=col1" in n and "table=cooked" in n for n in h.nodes_full)


def test__ctas_execute_too_many_params_fails(holder):
    sql = """
    PREPARE my_plan AS SELECT $1 AS col1;
    CREATE TABLE fruit.cooked AS EXECUTE my_plan(5, 6);
    """
    with pytest.raises(
        SqlLeafException, match=r"Wrong number of parameters for prepared statement \(expected: 1, actual: 2\)"
    ):
        holder(sql=sql, dialect=DIALECT)


def test__ctas_execute_too_few_params_fails(holder):
    sql = """
    PREPARE my_plan AS SELECT $1 AS col1, $2 AS col2;
    CREATE TABLE fruit.cooked AS EXECUTE my_plan(5);
    """
    with pytest.raises(
        SqlLeafException, match=r"Wrong number of parameters for prepared statement \(expected: 2, actual: 1\)"
    ):
        holder(sql=sql, dialect=DIALECT)


def test__ctas_execute_ignoring_extra_params(holder):
    sql = """
    PREPARE my_plan AS SELECT 'Hello' AS col1;
    CREATE TABLE fruit.cooked AS EXECUTE my_plan(5);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [['literal["Hello"]', "column[fruit.cooked.col1]"]]
    assert h.nodes_full == [
        'literal[name="Hello" type=VARCHAR position=[query_depth=0 query_width=0 statement=1 select=0]]',
        "column[name=col1 type=VARCHAR properties=[kind=table table=cooked schema=fruit]]",
    ]


def test__ctas_execute_with_schema_table_fails(holder):
    sql = """
    CREATE TABLE source (name VARCHAR, age INT);
    PREPARE plan AS TABLE source;
    CREATE TABLE target AS EXECUTE plan;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)
    assert h.paths == [
        ["column[public.source.name]", "column[public.target.name]"],
        ["column[public.source.age]", "column[public.target.age]"],
    ]


def test__ctas_execute_with_table(holder):
    sql = """
    CREATE TABLE raw (name VARCHAR, kind VARCHAR);
    PREPARE plan AS TABLE raw;
    CREATE TABLE cooked AS EXECUTE plan;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=False)
    assert h.paths == [
        ["column[public.raw.name]", "column[public.cooked.name]"],
        ["column[public.raw.kind]", "column[public.cooked.kind]"],
    ]
    assert len(h.nodes) == 4
    assert len(h.edges) == 2


def test__ctas_with_named_columns(holder):
    sql = """
    CREATE TABLE fruit.cooked (col1, col2) AS
    SELECT name, kind FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.name]", "column[fruit.cooked.col1]"],
        ["column[fruit.raw.kind]", "column[fruit.cooked.col2]"],
    ]
    assert len(h.nodes) == 4
    assert len(h.edges) == 2


def test__ctas_with_cte(holder):
    sql = """
    CREATE TABLE fruit.cte AS
    WITH data(col1, col2) AS (
        SELECT name, kind FROM fruit.raw
    )
    SELECT * FROM data;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.name]", "column[data.col1]", "column[fruit.cte.col1]"],
        ["column[fruit.raw.kind]", "column[data.col2]", "column[fruit.cte.col2]"],
    ]
    assert len(h.nodes) == 6
    assert len(h.edges) == 4


def test__ctas_temp_table_unqualified_source(holder):
    sql = """
    CREATE TABLE users (first_name text, last_name text);
    CREATE TEMP TABLE tmp_c AS SELECT first_name, last_name FROM users;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert (
        h.queries_transformed[1].statement.sql(dialect=DIALECT)
        == "CREATE TEMPORARY TABLE pg_temp.tmp_c AS SELECT users.first_name AS first_name, users.last_name AS last_name FROM public.users AS users"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "column[pg_temp.tmp_c.first_name]"],
        ["column[public.users.last_name]", "column[pg_temp.tmp_c.last_name]"],
    ]


def test__ctas_star_from_table_returning_udf(holder):
    sql = """
    CREATE TABLE users (first_name text, last_name text);
    CREATE FUNCTION get_pairs() RETURNS TABLE(first_name text, last_name text) AS $$
        SELECT 'a'::text, 'b'::text
    $$ LANGUAGE SQL;
    CREATE TABLE new_t AS SELECT * FROM get_pairs();
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.queries_transformed[2].statement.sql(dialect=DIALECT) == (
        "CREATE TABLE public.new_t AS SELECT get_pairs.first_name AS first_name, get_pairs.last_name AS last_name "
        "FROM (SELECT CAST('a' AS TEXT) AS first_name, CAST('b' AS TEXT) AS last_name) AS get_pairs"
    )
    assert h.paths == [
        ['literal["a"]', "function[CAST]", "column[get_pairs.first_name]", "column[public.new_t.first_name]"],
        ['literal["b"]', "function[CAST]", "column[get_pairs.last_name]", "column[public.new_t.last_name]"],
    ]


def test__ctas_union_all_table_and_returns_table_udf(holder):
    sql = """
    CREATE TABLE users (first_name text, last_name text);
    CREATE FUNCTION get_pairs() RETURNS TABLE(first_name text, last_name text) AS $$
        SELECT 'a'::text, 'b'::text
    $$ LANGUAGE SQL;
    CREATE TABLE new_t AS SELECT * FROM users UNION ALL SELECT * FROM get_pairs();
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.queries_transformed[2].statement.sql(dialect=DIALECT) == (
        "CREATE TABLE public.new_t AS SELECT users.first_name AS first_name, users.last_name AS last_name "
        "FROM public.users AS users UNION ALL SELECT get_pairs.first_name AS first_name, get_pairs.last_name AS last_name "
        "FROM (SELECT CAST('a' AS TEXT) AS first_name, CAST('b' AS TEXT) AS last_name) AS get_pairs"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "column[public.new_t.first_name]"],
        ['literal["a"]', "function[CAST]", "column[get_pairs.first_name]", "column[public.new_t.first_name]"],
        ["column[public.users.last_name]", "column[public.new_t.last_name]"],
        ['literal["b"]', "function[CAST]", "column[get_pairs.last_name]", "column[public.new_t.last_name]"],
    ]


def test__ctas_union_all_between_two_literals(holder):
    sql = """
    CREATE TABLE new_t AS SELECT 1 AS n UNION ALL SELECT 2;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.queries_transformed[0].statement.sql(dialect=DIALECT) == (
        'CREATE TABLE public.new_t AS SELECT 1 AS n UNION ALL SELECT 2 AS "2"'
    )
    assert h.paths == [
        ["literal[1]", "column[public.new_t.n]"],
        ["literal[2]", "column[public.new_t.n]"],
    ]


def test__select_into_except_between_two_tables(holder):
    sql = """
    CREATE TABLE users (first_name text, last_name text);
    SELECT * INTO new_t FROM users EXCEPT SELECT * FROM users;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.queries_transformed[1].statement.sql(dialect=DIALECT) == (
        "CREATE TABLE public.new_t AS SELECT users.first_name AS first_name, users.last_name AS last_name "
        "FROM public.users AS users EXCEPT SELECT users.first_name AS first_name, users.last_name AS last_name "
        "FROM public.users AS users"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "column[public.new_t.first_name]"],
        ["column[public.users.first_name]", "column[public.new_t.first_name]"],
        ["column[public.users.last_name]", "column[public.new_t.last_name]"],
        ["column[public.users.last_name]", "column[public.new_t.last_name]"],
    ]


def test__ctas_intersect_returns_table_udf_and_table(holder):
    sql = """
    CREATE TABLE users (first_name text, last_name text);
    CREATE FUNCTION get_pairs() RETURNS TABLE(first_name text, last_name text) AS $$
        SELECT 'a'::text, 'b'::text
    $$ LANGUAGE SQL;
    CREATE TABLE new_t AS SELECT * FROM get_pairs() INTERSECT SELECT * FROM users;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.queries_transformed[2].statement.sql(dialect=DIALECT) == (
        "CREATE TABLE public.new_t AS SELECT get_pairs.first_name AS first_name, get_pairs.last_name AS last_name "
        "FROM (SELECT CAST('a' AS TEXT) AS first_name, CAST('b' AS TEXT) AS last_name) AS get_pairs "
        "INTERSECT SELECT users.first_name AS first_name, users.last_name AS last_name FROM public.users AS users"
    )
    assert h.paths == [
        ['literal["a"]', "function[CAST]", "column[get_pairs.first_name]", "column[public.new_t.first_name]"],
        ["column[public.users.first_name]", "column[public.new_t.first_name]"],
        ['literal["b"]', "function[CAST]", "column[get_pairs.last_name]", "column[public.new_t.last_name]"],
        ["column[public.users.last_name]", "column[public.new_t.last_name]"],
    ]


def test__ctas_returns_table_udf_row_in_cte_field_access(holder):
    sql = """
    CREATE TABLE users (first_name text, last_name text);
    CREATE FUNCTION get_pairs() RETURNS TABLE(first_name text, last_name text) AS $$
        SELECT 'a'::text, 'b'::text
    $$ LANGUAGE SQL;
    CREATE TABLE new_t AS WITH c AS (SELECT get_pairs() AS p) SELECT (c.p).first_name, (c.p).last_name FROM c;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.queries_transformed[2].statement.sql(dialect=DIALECT) == (
        "CREATE TABLE public.new_t AS WITH c AS (SELECT ROW(CAST('a' AS TEXT), CAST('b' AS TEXT)) AS p) "
        "SELECT (c.p).f1 AS first_name, (c.p).f2 AS last_name FROM c AS c"
    )
    assert h.paths == [
        ['literal["a"]', "function[CAST]", "row[]", "column[c.p]", "column[public.new_t.first_name]"],
        ['literal["b"]', "function[CAST]", "row[]", "column[c.p]", "column[public.new_t.last_name]"],
    ]


def test__ctas_star_from_derived_table_returning_udf_row(holder):
    sql = """
    CREATE TABLE users (first_name text, last_name text);
    CREATE FUNCTION get_pairs() RETURNS TABLE(first_name text, last_name text) AS $$
        SELECT 'a'::text, 'b'::text
    $$ LANGUAGE SQL;
    CREATE TABLE new_t AS SELECT (s.p).* FROM (SELECT get_pairs() AS p) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.queries_transformed[2].statement.sql(dialect=DIALECT) == (
        "CREATE TABLE public.new_t AS SELECT (s.p).f1 AS first_name, (s.p).f2 AS last_name "
        "FROM (SELECT ROW(CAST('a' AS TEXT), CAST('b' AS TEXT)) AS p) AS s"
    )
    assert h.paths == [
        ['literal["a"]', "function[CAST]", "row[]", "column[s.p]", "column[public.new_t.first_name]"],
        ['literal["b"]', "function[CAST]", "row[]", "column[s.p]", "column[public.new_t.last_name]"],
    ]


def test__ctas_star_from_table_returning_udf_with_renamed_columns(holder):
    sql = """
    CREATE TABLE users (first_name text, last_name text);
    CREATE FUNCTION get_pairs() RETURNS TABLE(first_name text, last_name text) AS $$
        SELECT 'a'::text, 'b'::text
    $$ LANGUAGE SQL;
    CREATE TABLE new_t AS SELECT g.* FROM get_pairs() AS g(a, b);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.queries_transformed[2].statement.sql(dialect=DIALECT) == (
        "CREATE TABLE public.new_t AS SELECT g.a AS a, g.b AS b "
        "FROM (SELECT CAST('a' AS TEXT) AS a, CAST('b' AS TEXT) AS b) AS g"
    )
    assert h.paths == [
        ['literal["a"]', "function[CAST]", "column[g.a]", "column[public.new_t.a]"],
        ['literal["b"]', "function[CAST]", "column[g.b]", "column[public.new_t.b]"],
    ]


def test__ctas_star_from_cte_row_column(holder):
    sql = """
    CREATE TABLE users (first_name text, last_name text);
    CREATE TABLE new_t AS WITH c AS (SELECT ROW(u.first_name, u.last_name) AS p FROM users u) SELECT (c.p).* FROM c;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.queries_transformed[1].statement.sql(dialect=DIALECT) == (
        "CREATE TABLE public.new_t AS WITH c AS (SELECT ROW(u.first_name, u.last_name) AS p FROM public.users AS u) "
        "SELECT (c.p).f1 AS f1, (c.p).f2 AS f2 FROM c AS c"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "row[]", "column[c.p]", "column[public.new_t.f1]"],
        ["column[public.users.last_name]", "row[]", "column[c.p]", "column[public.new_t.f2]"],
    ]
    assert len(h.nodes) == 6
    assert len(h.edges) == 5
