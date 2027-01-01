import os
import sys

import pytest
from sqlglot import exp

from sqlleaf.models.query import UserDefinedFunctionQuery
from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "postgres"


def to_sql(expressions: list[exp.Expr]) -> list[str]:
    return [e.sql(dialect="postgres") for e in expressions]


def test__udf_params(holder):
    sql = """
    CREATE FUNCTION hello(username TEXT) RETURNS TEXT AS $$
        SELECT 'Hello ' || username;
    $$ LANGUAGE SQL;

    CREATE TABLE target(name VARCHAR);
    INSERT INTO public.target (name) SELECT hello('world');
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[0].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    assert query.return_type == exp.DataType.build("TEXT")
    assert query.language == "sql"

    assert h.paths == [['literal["Hello world"]', "column[public.target.name]"]]
    assert len(h.nodes) == 2
    assert len(h.edges) == 1

    insert_query = h.holders[2]
    insert_after = ["INSERT INTO public.target (name) SELECT 'Hello world' AS name"]

    actual_after = [insert_query.transformed.statement]
    assert to_sql(actual_after) == insert_after


def test__udf_positional_params(holder):
    sql = """
    CREATE FUNCTION hello(TEXT) RETURNS TEXT AS $$
        SELECT 'Hello ' || COALESCE($1, 'Guest');
    $$ LANGUAGE SQL;

    CREATE TABLE target(name VARCHAR);
    INSERT INTO public.target (name) SELECT hello('world');
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[0].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    assert query.return_type == exp.DataType.build("TEXT")
    assert query.language == "sql"

    assert h.paths == [
        ['literal["Hello "]', "function[DPIPE]", "column[public.target.name]"],
        ['literal["world"]', "function[COALESCE]", "function[DPIPE]", "column[public.target.name]"],
        ['literal["Guest"]', "function[COALESCE]", "function[DPIPE]", "column[public.target.name]"],
    ]
    assert len(h.nodes) == 6
    assert len(h.edges) == 5

    insert_query = h.holders[2]
    insert_after = ["INSERT INTO public.target (name) SELECT 'Hello ' || COALESCE('world', 'Guest') AS name"]
    actual_after = [insert_query.transformed.statement]
    assert to_sql(actual_after) == insert_after


def test__udf_inout_params(holder):
    sql = """
    CREATE FUNCTION hello(INOUT TEXT) AS $$
        SELECT 'Hello ' || $1;
    $$ LANGUAGE SQL;

    CREATE TABLE target(name VARCHAR);
    INSERT INTO public.target (name) SELECT hello('world');
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[0].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    assert query.return_type == exp.DataType.build("TEXT")
    assert query.language == "sql"

    assert h.paths == [['literal["Hello world"]', "column[public.target.name]"]]
    assert len(h.nodes) == 2
    assert len(h.edges) == 1

    insert_query = h.holders[2]
    # $1 is replaced by 'world'
    insert_after = ["INSERT INTO public.target (name) SELECT 'Hello world' AS name"]

    actual_after = [insert_query.transformed.statement]
    assert to_sql(actual_after) == insert_after


def test__udf_default_params(holder):
    sql = """
    CREATE FUNCTION hello(username TEXT DEFAULT 'World') RETURNS TEXT AS $$
        SELECT 'Hello ' || $1;
    $$ LANGUAGE SQL;

    CREATE TABLE target(name VARCHAR);
    INSERT INTO public.target (name) SELECT hello();
    INSERT INTO public.target (name) SELECT hello('There');
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[0].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    assert query.return_type == exp.DataType.build("TEXT")
    assert query.language == "sql"

    assert h.paths == [
        ['literal["Hello World"]', "column[public.target.name]"],
        ['literal["Hello There"]', "column[public.target.name]"],
    ]
    assert len(h.nodes) == 3
    assert len(h.edges) == 2

    insert_query = h.holders[2]
    insert_after = ["INSERT INTO public.target (name) SELECT 'Hello World' AS name"]
    actual_after = [insert_query.transformed.statement]
    assert to_sql(actual_after) == insert_after

    insert_after_2 = ["INSERT INTO public.target (name) SELECT 'Hello There' AS name"]
    actual_after = [h.holders[3].transformed.statement]
    assert to_sql(actual_after) == insert_after_2


def test__udf_return_parameter(holder):
    sql = """
    CREATE FUNCTION hello(username TEXT) RETURNS TEXT LANGUAGE SQL RETURN $1;

    CREATE TABLE target(age TEXT);
    INSERT INTO public.target (age) SELECT hello('World');
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[0].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    assert query.return_type == exp.DataType.build("TEXT")
    assert query.language == "sql"

    assert h.paths == [['literal["World"]', "column[public.target.age]"]]
    assert len(h.nodes) == 2
    assert len(h.edges) == 1

    insert_query = h.holders[2]
    insert_after = ["INSERT INTO public.target (age) SELECT 'World' AS age"]

    actual_after = [insert_query.transformed.statement]
    assert to_sql(actual_after) == insert_after


def test__udf_any_type_fallback(holder):
    sql = """
    CREATE FUNCTION hello(anyelement) RETURNS anyelement AS $$
        SELECT $1
    $$ LANGUAGE sql;

    CREATE TABLE target(age INT);
    INSERT INTO public.target (age) SELECT hello(2);
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[0].original
    assert isinstance(query, UserDefinedFunctionQuery)

    # In Postgres, columns from tables take precedence over columns from tables if their names match
    insert_query_1 = h.holders[2]
    insert_after_1 = ["INSERT INTO public.target (age) SELECT 2 AS age"]
    actual_after_1 = [insert_query_1.transformed.statement]
    assert to_sql(actual_after_1) == insert_after_1


# TODO: these skip the execution of the inner queries completely; do not include in lineage
cases = ["STRICT", "RETURNS NULL ON NULL INPUT"]


@pytest.mark.parametrize("case", cases)
def test__udf_null_on_null_input(holder, case: str):
    sql = f"""
    CREATE FUNCTION hello(name TEXT) RETURNS anyelement AS $$
        SELECT $1
    $$
    {case}
    LANGUAGE SQL;

    CREATE TABLE target(age TEXT);
    INSERT INTO public.target (age) SELECT hello(null);
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[0].original
    assert isinstance(query, UserDefinedFunctionQuery)

    # In Postgres, columns from tables take precedence over columns from tables if their names match
    insert_query_1 = h.holders[2]
    insert_after_1 = ["INSERT INTO public.target (age) SELECT NULL AS age"]
    actual_after_1 = [insert_query_1.transformed.statement]
    assert to_sql(actual_after_1) == insert_after_1


def test__udf_parameter_column_precedence(holder):
    sql = """
    CREATE TABLE people(name TEXT);
    CREATE FUNCTION hello(name TEXT) RETURNS TEXT AS $$
        SELECT name FROM people;
    $$ LANGUAGE sql;

    CREATE TABLE target(name TEXT);
    INSERT INTO public.target (name) SELECT hello('World');
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[1].original
    assert isinstance(query, UserDefinedFunctionQuery)

    # In Postgres, columns from tables take precedence over columns from tables if their names match
    insert_query_1 = h.holders[3]
    insert_after_1 = ["INSERT INTO public.target (name) SELECT people.name AS name FROM public.people AS people"]
    actual_after_1 = [insert_query_1.transformed.statement]
    assert to_sql(actual_after_1) == insert_after_1


# TODO: old syntax: SELECT concat_lower_or_upper(a := 'Hello', uppercase := true, b := 'World');
# TODO: check that RETURNS SETOF == unsupported


def test__udf_precedence_table_column_wins_over_param_inside_cte(holder):
    sql = """
    CREATE TABLE people (x INT);
    CREATE TABLE cities (y INT);
    CREATE TABLE target (v INT);

    CREATE FUNCTION hello(x INT) RETURNS INT AS $$
      WITH c AS (SELECT x FROM people) SELECT c.x FROM c;
    $$ LANGUAGE SQL;

    INSERT INTO target (v) SELECT hello(p.y) FROM cities p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[public.people.x]", "column[c.x]", "column[public.target.v]"]]


def test__udf_precedence_param_resolves_to_param_inside_cte(holder):
    sql = """
    CREATE TABLE people (y INT);
    CREATE TABLE target (v INT);

    CREATE FUNCTION hello(x INT) RETURNS INT AS $$
      WITH c AS (SELECT x AS z) SELECT c.z FROM c;
    $$ LANGUAGE SQL;

    INSERT INTO target (v) SELECT hello(p.y) FROM people p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[public.people.y]", "column[c.z]", "column[public.target.v]"]]


def test__udf_outer_query_column_wins_over_param(holder):
    sql = """
    CREATE TABLE people (x INT);
    CREATE TABLE cities (y INT);
    CREATE TABLE target (v INT);

    CREATE FUNCTION hello(x INT) RETURNS INT AS $$
      SELECT (SELECT x FROM cities) FROM people;
    $$ LANGUAGE SQL;

    INSERT INTO target (v) SELECT hello(p.y) FROM cities p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[public.people.x]", "column[public.target.v]"]]


def test__udf_cte_column_wins_over_param(holder):
    sql = """
    CREATE TABLE cities (y INT);
    CREATE TABLE target (v INT);

    CREATE FUNCTION hello(x INT) RETURNS INT AS $$
      WITH c AS (SELECT 1 AS x) SELECT x FROM c;
    $$ LANGUAGE SQL;

    INSERT INTO target (v) SELECT hello(p.y) FROM cities p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["literal[1]", "column[c.x]", "column[public.target.v]"]]


def test__udf_derived_table_column_wins_over_param(holder):
    sql = """
    CREATE TABLE people (x INT);
    CREATE TABLE cities (y INT);
    CREATE TABLE target (v INT);

    CREATE FUNCTION hello(x INT) RETURNS INT AS $$
      SELECT x FROM (SELECT s.x FROM people s) d;
    $$ LANGUAGE SQL;

    INSERT INTO target (v) SELECT hello(p.y) FROM cities p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[public.people.x]", "column[public.target.v]"]]


def test__udf_param_wins_over_nested_subquery_table_column(holder):
    sql = """
    CREATE TABLE people (a INT);
    CREATE TABLE cities (x INT);
    CREATE TABLE target (v INT);

    CREATE FUNCTION hello(x INT) RETURNS INT AS $$
      SELECT x FROM people WHERE EXISTS (SELECT 1 FROM cities);
    $$ LANGUAGE SQL;

    INSERT INTO target (v) SELECT hello(p.a) FROM people p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[public.people.a]", "column[public.target.v]"]]


def test__udf_param_qualified_with_function_name(holder):
    sql = """
    CREATE TABLE people (x INT);
    CREATE TABLE cities (y INT);
    CREATE TABLE target (v INT);

    CREATE FUNCTION hello(x INT) RETURNS INT AS $$
      SELECT hello.x + people.x FROM people;

    $$ LANGUAGE SQL;
    INSERT INTO target (v) SELECT hello(p.y) FROM cities p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[public.cities.y]", "function[ADD]", "column[public.target.v]"],
        ["column[public.people.x]", "function[ADD]", "column[public.target.v]"],
    ]


def test__udf_argument_alias_capture(holder):
    sql = """
    CREATE TABLE people (a INT);
    CREATE TABLE cities (b INT);
    CREATE TABLE target (v INT);

    CREATE FUNCTION hello(p INT) RETURNS INT AS $$
      SELECT p + s.b FROM cities s;
    $$ LANGUAGE SQL;

    INSERT INTO target (v) SELECT hello(s.a) FROM people s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[public.people.a]", "function[ADD]", "column[public.target.v]"],
        ["column[public.cities.b]", "function[ADD]", "column[public.target.v]"],
    ]


def test__udf_outer_query_column_wins_over_param_inside_cte(holder):
    sql = """
    CREATE TABLE people (x INT);
    CREATE TABLE target (v INT);

    CREATE FUNCTION hello(x INT) RETURNS INT AS $$
      SELECT (WITH c AS (SELECT x) SELECT x FROM c) FROM people;
    $$ LANGUAGE SQL;

    INSERT INTO target (v) SELECT hello(5);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[public.people.x]", "column[c.x]", "column[public.target.v]"]]
