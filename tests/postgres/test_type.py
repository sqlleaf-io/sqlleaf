import os
import sys

import pytest

from sqlleaf.exception import MappingError
from sqlleaf.models.query import TypeQuery
from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "postgres"


schemas = ["", "food."]


@pytest.mark.parametrize("case", schemas)
def test_type_composite(holder, case: str):
    sql = f"""
    CREATE TYPE {case}fruit AS (
        name VARCHAR,
        age INT
    );
    CREATE TABLE target (name {case}fruit);
    INSERT INTO public.target (name) SELECT ROW('apple', 5);
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ['literal["apple"]', "row[]", "column[public.target.name:name]"],
        ["literal[5]", "row[]", "column[public.target.name:age]"],
    ]
    assert h.nodes_full == [
        "row[type=record position=[query_depth=0 query_width=0 statement=2 select=0]]",
        'literal[name="apple" type=VARCHAR position=[query_depth=0 query_width=0 statement=2 select=0 func_depth=0 func_arg=0]]',
        "literal[name=5 type=INT position=[query_depth=0 query_width=0 statement=2 select=0 func_depth=0 func_arg=1]]",
        "column[name=name type=VARCHAR properties=[kind=table table=target schema=public field=name]]",
        "column[name=name type=INT properties=[kind=table table=target schema=public field=age]]",
    ]
    assert len(h.nodes) == 5
    assert len(h.edges) == 4
    assert [TypeQuery] == h.query_types[:1]


def test_type_composite_nested(holder):
    sql = """
    CREATE TYPE status AS (
        kind VARCHAR
    );
    CREATE TYPE fruit AS (
        name VARCHAR,
        status status
    );
    CREATE TABLE target (some fruit);
    INSERT INTO public.target (some) SELECT ROW('apple', ROW('new'))::fruit;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ['literal["apple"]', "row[]", "column[public.target.some:name]"],
        ['literal["new"]', "row[]", "row[]", "column[public.target.some:status.kind]"],
    ]
    assert h.nodes_full == [
        "row[type=fruit properties=[fields=name:VARCHAR,status:status] position=[query_depth=0 query_width=0 statement=3 select=0]]",
        "row[type=status properties=[fields=kind:VARCHAR] position=[query_depth=0 query_width=0 statement=3 select=0 func_depth=0 func_arg=1]]",
        'literal[name="apple" type=VARCHAR position=[query_depth=0 query_width=0 statement=3 select=0 func_depth=0 func_arg=0]]',
        'literal[name="new" type=VARCHAR position=[query_depth=0 query_width=0 statement=3 select=0 func_depth=0:1 func_arg=0]]',
        "column[name=some type=VARCHAR properties=[kind=table table=target schema=public field=name]]",
        "column[name=some type=VARCHAR properties=[kind=table table=target schema=public field=status.kind]]",
    ]
    assert len(h.edges) == 5
    assert [TypeQuery, TypeQuery] == h.query_types[:2]


def test_type_enum(holder):
    sql = """
    CREATE TYPE fruit_enum AS ENUM ('apple', 'banana', 'cherry');
    CREATE TABLE target (name fruit_enum);
    INSERT INTO public.target (name) SELECT 'apple';
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [['literal["apple"]', "column[public.target.name]"]]
    assert h.nodes_full == [
        'literal[name="apple" type=VARCHAR position=[query_depth=0 query_width=0 statement=2 select=0]]',
        "column[name=name type=fruit_enum properties=[kind=table table=target schema=public]]",
    ]
    assert len(h.edges) == 1
    assert [TypeQuery] == h.query_types[:1]


# Unsupported syntax
def test_type_range(holder):
    sql = """
    CREATE FUNCTION time_subtype_diff(x time, y time)
    RETURNS float8 AS
        'SELECT EXTRACT(EPOCH FROM (x - y))'
    LANGUAGE sql STRICT IMMUTABLE;

    CREATE TYPE timerange AS RANGE (
        subtype = time,
        subtype_diff = time_subtype_diff
    );
    CREATE TABLE my_time (t timerange);

    -- INSERT INTO my_time (t) SELECT '[11:10, 23:00]'::timerange;
    """
    with pytest.raises(MappingError) as e:
        h = holder(sql=sql, dialect=DIALECT)
        assert e.value.args[0] == "Could not find type 'timerange'. Did you forget to define a 'CREATE TYPE' statement?"
        assert len(h.collected_queries.unsupported) == 1


# Unsupported syntax
def test_type_multirange(holder):
    sql = """
    CREATE TYPE float8_multirange AS MULTIRANGE (
        subtype = float8_range
    );
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert len(h.collected_queries.unsupported) == 1


# Test referencing a custom type in CREATE TABLE and INSERT
def test_type_usage_in_table_and_insert(holder):
    sql = """
    CREATE TYPE fruit AS ENUM ('apple', 'banana', 'cherry');
    CREATE TABLE recipe (food fruit);

    INSERT INTO recipe (food)
    SELECT 'apple'::fruit;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [['literal["apple"]', "function[CAST]", "column[public.recipe.food]"]]
    assert h.nodes_full == [
        'literal[name="apple" type=VARCHAR position=[query_depth=0 query_width=0 statement=2 select=0 func_depth=0 func_arg=0]]',
        "function[name=CAST type=fruit position=[query_depth=0 query_width=0 statement=2 select=0]]",
        "column[name=food type=fruit properties=[kind=table table=recipe schema=public]]",
    ]
    assert len(h.edges) == 2
    assert TypeQuery == h.query_types[0]


def test_type_temporary_schema_and_flag(holder):
    sql = """
    CREATE TYPE pg_temp.temp_fruit AS ENUM ('apple');
    CREATE TYPE perm_fruit AS ENUM ('apple');
    """
    h = holder(sql=sql, dialect=DIALECT)

    temp_query, perm_query = h.queries_original
    assert isinstance(temp_query, TypeQuery)
    assert temp_query.target_info.expression.sql() == "pg_temp.temp_fruit"
    assert temp_query.temporary
    assert perm_query.target_info.expression.sql() == "public.perm_fruit"
    assert not perm_query.temporary
