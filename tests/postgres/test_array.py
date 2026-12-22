import os
import sys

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
    assert h.queries_transformed[2].statement.sql(dialect=DIALECT) == "INSERT INTO public.target (first) SELECT source.my_arr[source.num] AS first FROM public.source AS source"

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


def test__array_constructor_element_paths(holder):
    sql = """
    CREATE TABLE items (a integer, b integer);
    CREATE TABLE dest (result integer[]);

    INSERT INTO dest (result)
    SELECT ARRAY[1, p.a + 2] AS result
    FROM items p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["literal[1]", "array[]", "column[public.dest.result]"],
        ["column[public.items.a]", "function[ADD]", "array[]", "column[public.dest.result]"],
        ["literal[2]", "function[ADD]", "array[]", "column[public.dest.result]"],
    ]


def test__array_subscript_function_result(holder):
    sql = """
    CREATE TABLE source (a text);
    CREATE TABLE target (first text);

    INSERT INTO target
    SELECT (string_to_array(a, ','))[3] AS first
    FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[public.source.a]", "function[STRING_TO_ARRAY]", "column[public.target.first]"],
        ['literal[","]', "function[STRING_TO_ARRAY]", "column[public.target.first]"],
    ]
    assert h.nodes_full == [
        'literal[name="," type=VARCHAR position=[query_depth=0 query_width=0 statement=2 select=0 func_depth=0 func_arg=1]]',
        "function[name=STRING_TO_ARRAY type=UNKNOWN position=[query_depth=0 query_width=0 statement=2 select=0]]",
        "column[name=a type=TEXT properties=[kind=table table=source schema=public]]",
        "column[name=first type=TEXT properties=[kind=table table=target schema=public]]",
    ]


def test__array_subquery_table_column(holder):
    sql = """
    CREATE TABLE items (a integer);
    CREATE TABLE dest (result integer[]);

    INSERT INTO dest (result)
    SELECT ARRAY(SELECT a FROM items) AS result;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [["column[public.items.a]", "array[]", "column[public.dest.result]"]]
    assert h.nodes_full == [
        "array[type=ARRAY<INT> position=[query_depth=0 query_width=0 statement=2 select=0]]",
        "column[name=result type=ARRAY<INT> properties=[kind=table table=dest schema=public]]",
        "column[name=a type=INT properties=[kind=table table=items schema=public]]",
    ]


def test__array_nested_constructors(holder):
    sql = """
    CREATE TABLE dest (first integer[], second integer[][]);

    INSERT INTO dest (first, second)
    SELECT array[], array[array[]];
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ["array[]", "column[public.dest.first]"],
        ["array[]", "array[]", "column[public.dest.second]"],
    ]
    assert h.nodes_full == [
        "array[type=ARRAY<NULL> position=[query_depth=0 query_width=0 statement=1 select=0]]",
        "array[type=ARRAY<ARRAY<NULL>> position=[query_depth=0 query_width=0 statement=1 select=1]]",
        "array[type=ARRAY<NULL> position=[query_depth=0 query_width=0 statement=1 select=1 func_depth=0 func_arg=0]]",
        "column[name=first type=ARRAY<INT> properties=[kind=table table=dest schema=public]]",
        "column[name=second type=ARRAY<ARRAY<INT>> properties=[kind=table table=dest schema=public]]",
    ]
