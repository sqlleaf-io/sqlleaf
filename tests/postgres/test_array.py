import os
import sys

import pytest

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


DIALECT = "postgres"


def test__array_subscript_column(holder):
    sql = """
    CREATE TABLE source (my_arr integer[], num integer);
    CREATE TABLE target (first integer);

    INSERT INTO target
    SELECT my_arr[num] AS first
    FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert (
        h.queries_transformed[2].statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (first) SELECT source.my_arr[source.num] AS first FROM public.source AS source"
    )

    assert h.paths == [["column[public.source.my_arr]", "column[public.target.first]"]]
    assert h.nodes_full == [
        "column[name=my_arr type=ARRAY<INT> properties=[kind=table table=source schema=public]]",
        "column[name=first type=INT properties=[kind=table table=target schema=public]]",
    ]


def test__array_subscript_subquery(holder):
    sql = """
    CREATE TABLE source (my_arr integer[]);
    CREATE TABLE target (first integer);

    INSERT INTO target
    SELECT my_arr[(SELECT 4)] AS first
    FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[public.source.my_arr]", "column[public.target.first]"]]
    assert h.nodes_full == [
        "column[name=my_arr type=ARRAY<INT> properties=[kind=table table=source schema=public]]",
        "column[name=first type=INT properties=[kind=table table=target schema=public]]",
    ]


def test__array_subscript_integer(holder):
    sql = """
    CREATE TABLE source (my_arr integer[]);
    CREATE TABLE target (first integer);

    INSERT INTO target
    SELECT my_arr[0] AS first
    FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[public.source.my_arr]", "column[public.target.first]"]]
    assert h.nodes_full == [
        "column[name=my_arr type=ARRAY<INT> properties=[kind=table table=source schema=public]]",
        "column[name=first type=INT properties=[kind=table table=target schema=public]]",
    ]


def test__array_subscript_function_result(holder):
    sql = """
    CREATE TABLE source (a integer);
    CREATE TABLE target (first integer);

    INSERT INTO target
    SELECT (array_function(a))[3] AS first
    FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[public.source.a]", "function[ARRAY_FUNCTION]", "column[public.target.first]"],
    ]
    assert h.nodes_full == [
        "function[name=ARRAY_FUNCTION type=UNKNOWN position=[query_depth=0 query_width=0 statement=2 select=0]]",
        "column[name=a type=INT properties=[kind=table table=source schema=public]]",
        "column[name=first type=INT properties=[kind=table table=target schema=public]]",
    ]


@pytest.mark.parametrize("expr", ["array[u.*]::text", "array[u]::text"])
def test__array_whole_row_in_array(holder, expr):
    sql = f"""
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text, last_name text);

    INSERT INTO public.target (first_name, last_name) SELECT {expr} AS first_name, u.last_name FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert (
        h.holders[2].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (first_name, last_name) SELECT CAST(ARRAY[ROW(u.first_name, u.last_name)] AS TEXT) AS first_name, u.last_name AS last_name FROM public.users AS u"
    )
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "function[ROW]",
            "function[ARRAY]",
            "function[CAST]",
            "column[public.target.first_name]",
        ],
        ["column[public.users.last_name]", "column[public.target.last_name]"],
        [
            "column[public.users.last_name]",
            "function[ROW]",
            "function[ARRAY]",
            "function[CAST]",
            "column[public.target.first_name]",
        ],
    ]


def test__array_of_columns(holder):
    sql = """
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text, last_name text);

    INSERT INTO public.target (first_name, last_name) SELECT array[u.first_name, u.last_name]::text AS first_name, u.last_name FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ["column[public.users.first_name]", "function[ARRAY]", "function[CAST]", "column[public.target.first_name]"],
        ["column[public.users.last_name]", "column[public.target.last_name]"],
        ["column[public.users.last_name]", "function[ARRAY]", "function[CAST]", "column[public.target.first_name]"],
    ]


def test__array_of_literals_is_a_literal(holder):
    sql = """
    CREATE TABLE target(first_name text);

    INSERT INTO public.target (first_name) SELECT array[1, 2]::text AS first_name;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [["literal[{1,2}]", "function[CAST]", "column[public.target.first_name]"]]
