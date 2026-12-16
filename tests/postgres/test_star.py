import os
import sys

import pytest

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "postgres"

WHOLE_ROW_ARGUMENT_SQL = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE dest (result TEXT);
    INSERT INTO dest SELECT {expression} FROM items q {join} items p ON {condition};
"""


def test__star_count_whole_row_on_inner_join(holder):
    sql = WHOLE_ROW_ARGUMENT_SQL.format(expression="COUNT(p.*)", join="INNER JOIN", condition="q.a = p.a")
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT COUNT(p) AS result "
        "FROM public.items AS q INNER JOIN public.items AS p ON p.a = q.a"
    )
    assert h.paths == [["column[public.items.*]", "function[COUNT]", "column[public.dest.result]"]]


@pytest.mark.parametrize("join, alias", [("LEFT JOIN", "p"), ("RIGHT JOIN", "q"), ("FULL JOIN", "p")])
def test__star_count_whole_row_on_nullable_side_of_outer_join(holder, join, alias):
    sql = WHOLE_ROW_ARGUMENT_SQL.format(expression=f"COUNT({alias}.*)", join=join, condition="FALSE")
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        f"INSERT INTO public.dest (result) SELECT COUNT({alias}.*) AS result "
        f"FROM public.items AS q {join} public.items AS p ON FALSE"
    )
    assert h.paths == [[f"star[{alias}]", "function[COUNT]", "column[public.dest.result]"]]
    assert any(f"properties=[source={alias}]" in name for name in h.nodes_full if name.startswith("star["))


def test__star_count_whole_row_in_nested_outer_join(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE dest (result TEXT);
    INSERT INTO dest SELECT COUNT(p.*) FROM items q LEFT JOIN (items p CROSS JOIN items r) ON FALSE;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT COUNT(p.*) AS result "
        "FROM public.items AS q LEFT JOIN (public.items AS p CROSS JOIN public.items AS r) ON FALSE"
    )
    assert h.paths == [["star[p]", "function[COUNT]", "column[public.dest.result]"]]


def test__star_count_whole_row_on_preserved_side_of_outer_join(holder):
    sql = WHOLE_ROW_ARGUMENT_SQL.format(expression="COUNT(q.*)", join="LEFT JOIN", condition="FALSE")
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT COUNT(q) AS result "
        "FROM public.items AS q LEFT JOIN public.items AS p ON FALSE"
    )
    assert h.paths == [["column[public.items.*]", "function[COUNT]", "column[public.dest.result]"]]


def test__star_count_whole_row_keeps_alias_that_a_column_shadows(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE shadow (p INT);
    CREATE TABLE dest (result TEXT);
    INSERT INTO dest SELECT COUNT(p.*) FROM items p CROSS JOIN shadow s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT COUNT(p.*) AS result "
        "FROM public.items AS p CROSS JOIN public.shadow AS s"
    )
    assert h.paths == [["column[public.items.*]", "function[COUNT]", "column[public.dest.result]"]]


def test__star_count_whole_row_keeps_alias_that_a_system_column_shadows(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE dest (result BIGINT);
    INSERT INTO dest SELECT COUNT(ctid.*) FROM items ctid;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT COUNT(ctid.*) AS result FROM public.items AS ctid"
    )
    assert h.paths == [["column[public.items.*]", "function[COUNT]", "column[public.dest.result]"]]


def test__star_function_star_is_one_whole_row_argument(holder):
    sql = WHOLE_ROW_ARGUMENT_SQL.format(expression="CONCAT(1, p.*, 2)", join="INNER JOIN", condition="q.a = p.a")
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT CONCAT(1, p, 2) AS result "
        "FROM public.items AS q INNER JOIN public.items AS p ON p.a = q.a"
    )
    assert h.paths == [
        ["literal[1]", "function[CONCAT]", "column[public.dest.result]"],
        ["column[public.items.*]", "function[CONCAT]", "column[public.dest.result]"],
        ["literal[2]", "function[CONCAT]", "column[public.dest.result]"],
    ]


def test__star_whole_row_star_in_aggregate_order_by(holder):
    sql = WHOLE_ROW_ARGUMENT_SQL.format(
        expression="ARRAY_AGG(p.* ORDER BY p.*)", join="INNER JOIN", condition="q.a = p.a"
    )
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ARRAY_AGG(p ORDER BY p) AS result "
        "FROM public.items AS q INNER JOIN public.items AS p ON p.a = q.a"
    )
    assert h.paths == [["column[public.items.*]", "function[ARRAY_AGG]", "column[public.dest.result]"]]


def test__star_count_unqualified_star_is_unchanged(holder):
    sql = WHOLE_ROW_ARGUMENT_SQL.format(expression="COUNT(*)", join="LEFT JOIN", condition="FALSE")
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT COUNT(*) AS result "
        "FROM public.items AS q LEFT JOIN public.items AS p ON FALSE"
    )
    assert h.paths == [["star[*]", "function[COUNT]", "column[public.dest.result]"]]


def test__star_array_whole_row_star_is_unchanged(holder):
    sql = WHOLE_ROW_ARGUMENT_SQL.format(expression="ARRAY[p.*]", join="LEFT JOIN", condition="FALSE")
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ARRAY[p.*] AS result "
        "FROM public.items AS q LEFT JOIN public.items AS p ON FALSE"
    )
    assert h.paths == [["star[p]", "array[]", "column[public.dest.result]"]]
