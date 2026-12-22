import os
import sys

import pytest

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


DIALECT = "postgres"


def test__fn_select(holder):
    sql = """
    CREATE TABLE source(name VARCHAR);
    CREATE TABLE target(name VARCHAR);

    INSERT INTO public.target (name) SELECT name(source) FROM public.source;
    """
    h = holder(sql=sql, dialect=DIALECT)
    # Find the INSERT holder explicitly (avoid relying on statement index ordering)
    assert (
        h.holders[2].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (name) SELECT source.name AS name FROM public.source AS source"
    )
    assert h.paths == [["column[public.source.name]", "column[public.target.name]"]]
    assert h.nodes_full == [
        "column[name=name type=VARCHAR properties=[kind=table table=source schema=public]]",
        "column[name=name type=VARCHAR properties=[kind=table table=target schema=public]]",
    ]


def test__fn_select_alias(holder):
    sql = """
    CREATE TABLE source(name VARCHAR);
    CREATE TABLE target(name VARCHAR);

    INSERT INTO public.target (name) SELECT name(s) FROM public.source s;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert (
        h.holders[2].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (name) SELECT s.name AS name FROM public.source AS s"
    )
    assert h.paths == [["column[public.source.name]", "column[public.target.name]"]]
    assert h.nodes_full == [
        "column[name=name type=VARCHAR properties=[kind=table table=source schema=public]]",
        "column[name=name type=VARCHAR properties=[kind=table table=target schema=public]]",
    ]


@pytest.mark.parametrize("selection", ["b(p.*)", "(p.*).b"])
def test__fn_selects_field_from_explicit_whole_row(holder, selection):
    sql = f"""
    CREATE TABLE source (b INT, p TEXT);
    CREATE TABLE target (value INT);
    INSERT INTO target SELECT {selection} FROM source p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert (
        h.holders[-1].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (value) SELECT p.b AS value FROM public.source AS p"
    )
    assert h.paths == [["column[public.source.b]", "column[public.target.value]"]]


@pytest.mark.parametrize("relation", ["source", "public.source"])
def test__fn_dot_call_uses_explicit_whole_row(holder, relation):
    sql = f"""
    CREATE TABLE source (value INT, p INT);
    CREATE FUNCTION twice(source) RETURNS INT LANGUAGE SQL AS $$ SELECT $1.value * 2 $$;
    CREATE TABLE target (value INT);
    INSERT INTO target SELECT p.twice FROM {relation} p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert (
        h.holders[-1].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (value) SELECT p.value * 2 AS value FROM public.source AS p"
    )
    assert h.paths == [
        ["column[public.source.value]", "function[MUL]", "column[public.target.value]"],
        ["literal[2]", "function[MUL]", "column[public.target.value]"],
    ]


def test__fn_matching_udf_takes_precedence_in_call_syntax(holder):
    sql = """
    CREATE TABLE source (b INT, p TEXT);
    CREATE FUNCTION b(source) RETURNS INT LANGUAGE SQL AS $$ SELECT $1.b + 1 $$;
    CREATE TABLE target (from_call INT, from_field INT);
    INSERT INTO target SELECT b(p.*), p.b FROM source p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert (
        h.holders[-1].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (from_call, from_field) "
        "SELECT p.b + 1 AS from_call, p.b AS from_field FROM public.source AS p"
    )
    assert h.paths == [
        ["column[public.source.b]", "column[public.target.from_field]"],
        ["column[public.source.b]", "function[ADD]", "column[public.target.from_call]"],
        ["literal[1]", "function[ADD]", "column[public.target.from_call]"],
    ]


def test__fn_bare_argument_can_bind_to_a_shadowing_column(holder):
    sql = """
    CREATE TABLE source (b INT, p TEXT);
    CREATE FUNCTION b(TEXT) RETURNS TEXT LANGUAGE SQL AS $$ SELECT upper($1) $$;
    CREATE TABLE target (value TEXT);
    INSERT INTO target SELECT b(p) FROM source p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert (
        h.holders[-1].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (value) SELECT UPPER(p.p) AS value FROM public.source AS p"
    )
    assert h.paths == [["column[public.source.p]", "function[UPPER]", "column[public.target.value]"]]


def test__fn_selects_field_from_composite_column(holder):
    sql = """
    CREATE TYPE pair AS (x INT, y INT);
    CREATE TABLE source (c pair);
    CREATE TABLE target (value INT);
    INSERT INTO target SELECT x(w.c) FROM source w;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert (
        h.holders[-1].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (value) SELECT (w.c).x AS value FROM public.source AS w"
    )
    assert h.paths == [["column[public.source.c:x]", "column[public.target.value]"]]


@pytest.mark.parametrize("selection", ["x(ROW(1, 2)::pair)", "(ROW(1, 2)::pair).x"])
def test__fn_runs_before_row_star_simplification(holder, selection):
    sql = f"""
    CREATE TYPE pair AS (x INT, y INT);
    CREATE TABLE target (value INT, x INT, y INT);
    INSERT INTO target SELECT {selection}, (ROW(3, 4)::pair).*;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert (
        h.holders[-1].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (value, x, y) SELECT 1 AS value, 3 AS x, 4 AS y"
    )
    assert h.paths == [
        ["literal[1]", "column[public.target.value]"],
        ["literal[3]", "column[public.target.x]"],
        ["literal[4]", "column[public.target.y]"],
    ]


def test__fn_parenthesizes_call_below_expression_star(holder):
    sql = """
    CREATE TABLE source (a INT);
    CREATE FUNCTION mk(source) RETURNS source LANGUAGE SQL AS $$ SELECT $1 $$;
    CREATE TABLE target (value INT);
    INSERT INTO target SELECT (p.mk).* FROM source p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert (
        h.holders[-1].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (value) SELECT p.a AS value FROM public.source AS p"
    )
    assert h.paths == [["column[public.source.a]", "column[public.target.value]"]]


def test__fn_in_update_set(holder):
    sql = """
    CREATE TYPE pair AS (x INT, y INT);
    CREATE TABLE items (payload pair);
    CREATE TABLE dest (x INT);
    UPDATE dest SET x = x(p.payload) FROM items p;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert (
        h.holders[-1].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.dest (x) SELECT (p.payload).x AS x FROM public.items AS p"
    )
    assert h.paths == [["column[public.items.payload:x]", "column[public.dest.x]"]]
