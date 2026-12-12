import os
import sys
import typing as t

from sqlglot import exp

from sqlleaf.models.query import UserDefinedFunctionQuery
from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "postgres"


def to_sql(expressions: list[exp.Expr]) -> list[str]:
    return [e.sql(dialect="postgres") for e in expressions]


def test__udf_simple(holder):
    sql = """
    CREATE FUNCTION hello() RETURNS TEXT AS $$
        SELECT 'Hello';
    $$ LANGUAGE SQL;

    CREATE TABLE target(name VARCHAR);
    INSERT INTO public.target (name) SELECT hello();
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[0].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    assert query.return_type == exp.DataType.build("TEXT")
    assert query.language == "sql"

    insert_query = h.holders[2]
    insert_after = ["INSERT INTO public.target (name) SELECT (SELECT 'Hello' AS hello) AS name"]
    actual_after = [insert_query.transformed.statement]
    assert to_sql(actual_after) == insert_after

    assert h.paths == [['literal["Hello"]', "column[public.target.name]"]]
    assert len(h.nodes) == 2
    assert len(h.edges) == 1


def test__udf_schema(holder):
    sql = """
    CREATE FUNCTION greetings.hello() RETURNS TEXT AS $$
        SELECT 'Hello';
    $$ LANGUAGE SQL;

    CREATE TABLE target(name VARCHAR);
    INSERT INTO public.target (name) SELECT greetings.hello();
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[0].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name == "greetings"
    assert query.return_type == exp.DataType.build("TEXT")
    assert query.language == "sql"

    insert_query = h.holders[2]
    insert_after = ["INSERT INTO public.target (name) SELECT (SELECT 'Hello' AS hello) AS name"]
    actual_after = [insert_query.transformed.statement]
    assert to_sql(actual_after) == insert_after

    assert h.paths == [['literal["Hello"]', "column[public.target.name]"]]
    assert len(h.nodes) == 2
    assert len(h.edges) == 1


# TODO: we can distinguish between system and user functions yet
# def test__udf_unknown_function_fails(holder):
#     with pytest.raises(SqlLeafException) as e:
#         sql = """
#         CREATE TABLE target(name VARCHAR);
#         INSERT INTO public.target (name) SELECT hello();
#         """
#         holder(sql=sql, dialect=DIALECT)
#
#     assert e.value.args[0] == "Could not find 'hello' of type 'udf' in mapping."


def test__udf_schema_distinction(holder):
    sql = """
    CREATE FUNCTION hello() RETURNS TEXT LANGUAGE SQL RETURN 'no_schema';
    CREATE FUNCTION greetings.hello() RETURNS TEXT LANGUAGE SQL RETURN 'yes_schema';

    CREATE TABLE target(age INT);
    INSERT INTO public.target (age) SELECT hello();
    INSERT INTO public.target (age) SELECT greetings.hello();
    """
    h = holder(sql=sql, dialect=DIALECT)

    udf1 = h.holders[0].original
    assert isinstance(udf1, UserDefinedFunctionQuery)
    assert udf1.function_name == "hello"
    assert udf1.schema_name is None

    udf2 = h.holders[1].original
    assert isinstance(udf2, UserDefinedFunctionQuery)
    assert udf2.function_name == "hello"
    assert udf2.schema_name == "greetings"

    assert to_sql([h.holders[3].transformed.statement]) == [
        "INSERT INTO public.target (age) SELECT (SELECT 'no_schema' AS no_schema) AS age"
    ]
    assert to_sql([h.holders[4].transformed.statement]) == [
        "INSERT INTO public.target (age) SELECT (SELECT 'yes_schema' AS yes_schema) AS age"
    ]

    assert h.paths == [
        ['literal["no_schema"]', "column[public.target.age]"],
        ['literal["yes_schema"]', "column[public.target.age]"],
    ]


def test__udf_select(holder):
    sql = """
    CREATE FUNCTION hello() RETURNS TEXT AS $$
        SELECT 'Hello';
    $$ LANGUAGE SQL;

    CREATE TABLE target(name VARCHAR);
    INSERT INTO public.target (name) SELECT hello();
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[0].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    assert query.return_type == exp.DataType.build("TEXT")
    assert query.language == "sql"

    insert_query = h.holders[2]
    insert_after = ["INSERT INTO public.target (name) SELECT (SELECT 'Hello' AS hello) AS name"]
    actual_after = [insert_query.transformed.statement]
    assert to_sql(actual_after) == insert_after

    assert h.paths == [['literal["Hello"]', "column[public.target.name]"]]
    assert len(h.nodes) == 2
    assert len(h.edges) == 1


def test__udf_values(holder):
    sql = """
    CREATE FUNCTION hello() RETURNS TEXT AS $$
        SELECT 'Hello';
    $$ LANGUAGE SQL;

    CREATE TABLE target(name VARCHAR);
    INSERT INTO public.target (name) VALUES (hello());
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[0].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    assert query.return_type == exp.DataType.build("TEXT")
    assert query.language == "sql"

    insert_query = h.holders[2]
    insert_after = ["INSERT INTO public.target (name) SELECT (SELECT 'Hello' AS hello) AS name"]
    actual_after = [insert_query.transformed.statement]
    assert to_sql(actual_after) == insert_after

    assert h.paths == [['literal["Hello"]', "column[public.target.name]"]]
    assert len(h.nodes) == 2
    assert len(h.edges) == 1


def test__udf_composite_return_star(holder):
    sql = """
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text, last_name text);

    CREATE FUNCTION get_user() RETURNS users AS $$ SELECT m.* FROM users m LIMIT 1 $$ LANGUAGE SQL;

    INSERT INTO public.target (first_name, last_name) SELECT (get_user()).* FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)

    insert_query = h.holders[3]
    insert_after = [
        "INSERT INTO public.target (first_name, last_name) SELECT (SELECT m.first_name AS first_name FROM public.users AS m LIMIT 1) AS first_name, (SELECT m.last_name AS last_name FROM public.users AS m LIMIT 1) AS last_name FROM public.users AS u"
    ]
    assert to_sql([insert_query.transformed.statement]) == insert_after

    assert h.paths == [
        ["column[public.users.first_name]", "column[public.target.first_name]"],
        ["column[public.users.last_name]", "column[public.target.last_name]"],
    ]


def test__udf_composite_return_field(holder):
    sql = """
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text);

    CREATE FUNCTION get_user() RETURNS users AS $$ SELECT m.* FROM users m LIMIT 1 $$ LANGUAGE SQL;

    INSERT INTO public.target (first_name) SELECT (get_user()).first_name FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)

    insert_query = h.holders[3]
    insert_after = [
        "INSERT INTO public.target (first_name) SELECT (SELECT m.first_name AS first_name FROM public.users AS m LIMIT 1) AS first_name FROM public.users AS u"
    ]
    assert to_sql([insert_query.transformed.statement]) == insert_after

    assert h.paths == [
        ["column[public.users.first_name]", "column[public.target.first_name]"],
    ]


def test__udf_returns_table_star(holder):
    sql = """
    CREATE TABLE target(first_name text, last_name text);

    CREATE FUNCTION get_pairs() RETURNS TABLE(first_name text, last_name text) AS $$ SELECT 'a'::text, 'b'::text $$ LANGUAGE SQL;

    INSERT INTO public.target (first_name, last_name) SELECT (get_pairs()).*;
    """
    h = holder(sql=sql, dialect=DIALECT)

    insert_query = h.holders[2]
    insert_after = [
        "INSERT INTO public.target (first_name, last_name) SELECT (SELECT CAST('a' AS TEXT) AS a) AS first_name, (SELECT CAST('b' AS TEXT) AS b) AS last_name"
    ]
    assert to_sql([insert_query.transformed.statement]) == insert_after

    assert h.paths == [
        ['literal["a"]', "function[CAST]", "column[public.target.first_name]"],
        ['literal["b"]', "function[CAST]", "column[public.target.last_name]"],
    ]
